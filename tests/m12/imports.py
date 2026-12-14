"""M12 imports step (docs/contracts/m12.md §6): importCsv writes a CSV into an existing workbook as one
transaction equal to the matching edits (empty fields clear, ragged records leave the rest), with
apply's exactly-once and undo rules; open and importCsv refuse files over maxImportBytes and XLSX
parts expanding over maxImportExpandedBytes with ImportTooLarge, and workbooks over the limits with
WorkbookTooLarge, without trapping; and the engine's linear memory stays within the bound on the
largest legal files and on every refused one, measured by the M12 instance hook."""

import io
import random
import struct
import sys
import tempfile
import zipfile
from pathlib import Path

from harness import (ENGINE_MEMORY_BOUND, ROOT, SEED, Book, Failures, L, b, build, cell_ref, col_name, csv_bytes, details,
                     instance_stats, serving, short)

TEMPLATE = ROOT / "tests/m8/fixtures/revenue-v1.xlsx"
SAMPLES = [
    b"name,qty,price,total\r\nA,3,2.5,=B2*C2\r\nB,4,1.25,=B3*C3\r\n,,,=SUM(D2:D3)\r\n",
    "\ufeffcity,share,when\n\"Paris, FR\",8%,2026-12-14\n\"say \"\"hi\"\"\",\"$1,234.50\",=TODAY()-TODAY()\n".encode(),
    b"a\nb,c,d\n\ne,,f\n\"multi\nline\",=LEN(A5)\r",
    b"1E+20,TRUE,#N/A,  padded  ,=1/0\n'quoted,-0,0.1,=0.1+0.2",
]


def edits_for(rows, anchor_row, anchor_col, sheet="Sheet1"):
    out = []
    for r, record in enumerate(rows):
        for c, field in enumerate(record):
            out.append({"ref": cell_ref(sheet, anchor_row + r, anchor_col + c), "input": field})
    return out


def parse(data):
    """The gate's own RFC 4180 reader for well-formed samples (m10 §4)."""
    text = data.decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    rows, row, field, i, quoted = [], [], "", 0, False
    while i < len(text):
        ch = text[i]
        if quoted:
            if ch == '"' and text[i + 1:i + 2] == '"':
                field += '"'
                i += 1
            elif ch == '"':
                quoted = False
            else:
                field += ch
        elif ch == '"':
            quoted = True
        elif ch == ",":
            row.append(field)
            field = ""
        elif ch in "\r\n":
            row.append(field)
            rows.append(row)
            row, field = [], ""
            if ch == "\r" and text[i + 1:i + 2] == "\n":
                i += 1
        else:
            field += ch
        i += 1
    if field or row:
        row.append(field)
        rows.append(row)
    return rows


def import_csv(book, data, ref="A1", **extra):
    return book.call("importCsv", {"requestId": book.next_key(), "ref": ref, "bytes": b(data), **extra})


def equivalence(failures, bridge):
    for i, data in enumerate(SAMPLES):
        opened = Book(bridge, create=False)
        done = opened.call("open", {"format": "csv", "bytes": b(data)})
        if not failures.check(f"sample {i}: open", done.ok, done.describe()):
            continue
        book = Book(bridge)
        imported = import_csv(book, data)
        if not failures.check(f"sample {i}: importCsv", imported.ok, imported.describe()):
            continue
        failures.expect(f"sample {i}: importCsv at A1 of a new workbook equals open", book.grid(), opened.grid())
        failures.expect(f"sample {i}: one transaction", imported.value.get("tx"), "1")
    # At an offset into a populated workbook, against the same edits applied in chunks.
    rng = random.Random(SEED + 8)
    for trial in range(3):
        rows = [[rng.choice(["", str(rng.randint(-50, 50)), f"=A{r + 1}*2", "word", "12%"])
                 for _ in range(rng.randint(1, 7))] for r in range(rng.randint(5, 40))]
        data = csv_bytes(rows)
        twin, book = Book(bridge), Book(bridge)
        setup = [{"op": "addSheet", "name": "In"}] + [{"ref": f"In!{col_name(c)}{r}", "input": str(r * c)}
                                                     for r in range(1, 40) for c in range(1, 12)] + \
                [{"ref": "A1", "input": "=SUM(In!A1:K60)"}, {"op": "setFormat", "ref": "In!C3:E9", "format": "0.00"}]
        for x in (twin, book):
            x.apply(setup)
        anchor = (rng.randint(1, 9), rng.randint(1, 5))
        before = book.head()
        imported = import_csv(book, data, cell_ref("In", *anchor))
        twin.chunks(edits_for(parse(data), *anchor, sheet="In"), 500)
        if not failures.check(f"offset trial {trial}: importCsv", imported.ok, imported.describe()):
            continue
        failures.expect(f"offset trial {trial}: the same grid as the matching edits", book.grid(), twin.grid())
        failures.expect(f"offset trial {trial}: exactly one transaction", imported.value.get("tx"), str(int(before["tx"]) + 1))
        since = book.call("changesSince", {"tx": before["tx"]})
        failures.expect(f"offset trial {trial}: one change set", len((since.value or {}).get("changes") or []), 1)
        edited = book.call("lastEdited", {"ref": cell_ref("In", *anchor)})
        entry = ((edited.value or {}).get("cells") or [[None]])[0][0]
        failures.expect(f"offset trial {trial}: lastEdited at the anchor", (entry or {}).get("tx"), imported.value.get("tx"))
        if trial == 0:
            failures.check("counts are present", isinstance(imported.value.get("counts"), dict), short(imported.value))
            previous = imported.value.get("previous")
            failures.check("previous is an edit list for a small import", isinstance(previous, list), short(previous))
            undo = book.apply(previous or [], baseTx=imported.value.get("tx"))
            failures.check("undo applies", undo.ok, undo.describe())
            failures.expect("undo restores the grid before the import", book.grid(), book.grid(at=before["tx"]))


def exactly_once(failures, bridge):
    book = Book(bridge)
    data = csv_bytes([[1, 2, 3], ["=A1+B1", "x", ""]])
    key = book.next_key()
    payload = {"requestId": key, "ref": "B2", "bytes": b(data)}
    copies = bridge.batch([("importCsv", [book.ctx(), payload])] * 3)
    failures.check("concurrent identical imports all succeed", all(c.ok for c in copies), [c.describe() for c in copies])
    failures.check("with identical bytes", len({c.json for c in copies}) == 1)
    failures.expect("one transaction", (book.head() or {}).get("tx"), "1")
    failures.expect("a retry with other bytes", book.call("importCsv", {**payload, "bytes": b(data + b"\n4")}).code, "RequestMismatch")
    failures.expect("a retry at another anchor", book.call("importCsv", {**payload, "ref": "B3"}).code, "RequestMismatch")
    failures.expect("an apply reusing the key", book.call("apply", {"requestId": key, "edits": []}).code, "RequestMismatch")
    failures.expect("a viewer imports", book.call("importCsv", {**payload, "requestId": 99}, role="viewer").code, "RoleForbidden")
    big = csv_bytes([[r, r * 2] for r in range(1, 400)])
    done = import_csv(book, big, "D1")
    failures.expect("previous is null above 500 entries", (done.value or {}).get("previous", "missing"), None)
    ragged = Book(bridge)
    ragged.apply([{"ref": f"{c}{r}", "input": "old"} for r in range(1, 4) for c in "ABC"])
    import_csv(ragged, b"new,,new\nnew\n")
    grid = ragged.grid()
    want = {(1, 1, 1): "new", (1, 1, 2): None, (1, 1, 3): "new", (1, 2, 1): "new", (1, 2, 2): "old", (1, 2, 3): "old",
            (1, 3, 1): "old"}
    for key, text in want.items():
        state = grid.cells.get(key) if not isinstance(grid, str) else None
        got = None if state is None else state[3]
        failures.expect(f"ragged import: cell {key}", got, text)


def refusals(failures, bridge):
    book = Book(bridge)
    book.apply([{"ref": "A1", "input": "keep"}])
    for label, data, ref, code, reason in (
            ("invalid UTF-8", b"a,b\n\xff\xfe,c\n", "A1", "InvalidCsv", None),
            ("an unterminated quote", b'a,"b\n', "A1", "InvalidCsv", None),
            ("a quote in an unquoted field", b'a,b"c\n', "A1", "InvalidCsv", None),
            ("text after a closing quote", b'"a"x,b\n', "A1", "InvalidCsv", None),
            ("a field past column XFD", b"1,2,3\n", "XFC1", "InvalidCsv", "offSheet"),
            ("a record past row 1,048,576", b"1\n2\n", "A1048576", "InvalidCsv", "offSheet"),
            ("a field over 32,767 characters", b"x" * 32768, "A1", "CellTooLong", None),
            ("a range anchor", b"1", "A1:B2", "NotSingleCell", None),
            ("an unknown tab", b"1", "Nope!A1", "MissingSheet", None)):
        refused = book.call("importCsv", {"requestId": book.next_key(), "ref": ref, "bytes": b(data)})
        failures.expect(f"importCsv {label}", refused.code, code)
        if reason:
            failures.expect(f"importCsv {label}: reason", (details(refused) or {}).get("reason"), reason)
    failures.expect("refused imports commit nothing", (book.head() or {}).get("tx"), "1")
    empty = import_csv(book, b"")
    failures.check("an empty file commits one empty transaction", empty.ok and empty.value.get("tx") == "2", empty.describe())
    failures.expect("importCsv with an unknown field", book.call("importCsv", {"requestId": 900, "ref": "A1", "bytes": b(b"1"),
                                                                               "format": "csv"}).code, "InvalidRequest")
    failures.expect("importCsv on an unknown workbook", Book(bridge, create=False).call(
        "importCsv", {"requestId": 1, "ref": "A1", "bytes": b(b"1")}).code, "WorkbookNotFound")


# ---------------------------------------------------------------- files at the size limits

def sized_csv(cells, formulas, size, rng):
    """A CSV of exactly size bytes with cells populated cells (rows of ten), formulas of them formulas."""
    per_row = 10
    rows = cells // per_row
    lines, placed, text_slots = [], 0, []
    for r in range(1, rows + 1):
        fields = [str(r)]
        for c in range(1, per_row):
            if placed < formulas:
                fields.append(f"=A{r}*{c}")
                placed += 1
            else:
                fields.append("t")
                text_slots.append((r - 1, c))
        lines.append(fields)
    base = len(csv_bytes(lines))
    if base > size or not text_slots or placed != formulas:
        raise ValueError("the limits leave no room for the requested size")
    per, rest = divmod(size - base, len(text_slots))
    for k, (r, c) in enumerate(text_slots):
        pad = per + (1 if k < rest else 0)
        lines[r][c] = "t" + "".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=pad))
    data = csv_bytes(lines)
    assert len(data) == size, (len(data), size)
    return data, rows * per_row, formulas


def xlsx(sheet_rows, shared=(), pad_to=None, huge_xml=None):
    """An XLSX from tests/m8/fixtures/revenue-v1.xlsx with sheet1 replaced."""
    source = zipfile.ZipFile(TEMPLATE)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in source.infolist():
            if info.filename in ("xl/worksheets/sheet1.xml", "xl/sharedStrings.xml"):
                continue
            z.writestr(info, source.read(info.filename))
        strings = list(shared) or ["Growth", "Base"]
        z.writestr("xl/sharedStrings.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="%d" uniqueCount="%d">%s</sst>'
                   % (len(strings), len(strings), "".join(f"<si><t>{s}</t></si>" for s in strings)))
        head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        with z.open("xl/worksheets/sheet1.xml", "w", force_zip64=True) as sheet:
            sheet.write(head.encode())
            if huge_xml:
                chunk = huge_xml[0]
                for _ in range(huge_xml[1]):
                    sheet.write(chunk)
            else:
                for r, row in enumerate(sheet_rows, 1):
                    cells = "".join(cell_xml(r, c, v) for c, v in enumerate(row, 1))
                    sheet.write(f'<row r="{r}">{cells}</row>'.encode())
            sheet.write(b"</sheetData></worksheet>")
        if pad_to:
            current = len(out.getvalue()) + 200
            if pad_to > current:
                z.writestr(zipfile.ZipInfo("docProps/pad.bin"), random.Random(1).randbytes(pad_to - current - 100),
                           compress_type=zipfile.ZIP_STORED)
    return out.getvalue()


def cell_xml(r, c, v):
    ref = f"{col_name(c)}{r}"
    if isinstance(v, str) and v.startswith("="):
        return f'<c r="{ref}"><f>{v[1:]}</f></c>'
    if isinstance(v, int) and not isinstance(v, bool) and v < 0:
        return f'<c r="{ref}" t="s"><v>{-v - 1}</v></c>'
    return f'<c r="{ref}"><v>{v}</v></c>'


def lie_about_size(data, name, declared):
    """Rewrite one entry's uncompressed size in its local header and the central directory."""
    out = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        info = z.getinfo(name)
    struct.pack_into("<I", out, info.header_offset + 22, declared)
    pos = 0
    while True:
        pos = out.find(b"PK\x01\x02", pos)
        if pos < 0:
            break
        length = struct.unpack_from("<H", out, pos + 28)[0]
        if bytes(out[pos + 46:pos + 46 + length]).decode() == name:
            struct.pack_into("<I", out, pos + 24, declared)
        pos += 4
    return bytes(out)


def bounded(failures, tmp, label, run):
    """Run one scenario in a fresh workerd; check memory, traps and that another workbook serves."""
    with serving(tmp / label.replace(" ", "-"), state=tmp / (label.replace(" ", "-") + "-state")) as (bridge, server):
        probe = Book(bridge)
        probe.apply([{"ref": "A1", "input": "=1+1"}])
        try:
            run(bridge)
        except Exception as error:  # noqa: BLE001
            failures.append(f"{label}: {type(error).__name__}: {short(str(error), 300)}")
        stats = instance_stats(bridge)
        failures.check(f"{label}: engine memory {stats.get('memoryPeak')} B within {ENGINE_MEMORY_BOUND} B",
                       isinstance(stats.get("memoryPeak"), int) and 0 < stats["memoryPeak"] <= ENGINE_MEMORY_BOUND, short(stats))
        failures.expect(f"{label}: no trap", stats.get("traps"), 0)
        after = probe.call("read", {"ref": "A1"})
        failures.check(f"{label}: another workbook still serves", after.ok, after.describe())


def limits(failures, tmp):
    rng = random.Random(SEED + 9)
    biggest, cells, formulas = sized_csv(L["maxCells"], L["maxFormulaCells"], L["maxImportBytes"], rng)
    over_bytes = biggest + b"\n1"
    many = (",".join(["1"] * 1000) + "\n").encode() * ((L["maxCells"] // 1000) + 2)
    rows = (L["maxCells"] // 2) // 20
    strings = ["s" + "".join(rng.choice("0123456789abcdef") for _ in range(30)) for _ in range(rows * 10)]
    legal_rows = [[(-(r * 10 + c) - 1) if c < 10 else (r * c + 0.5 if c < 15 else f"=K{r + 1}*{c}") for c in range(20)]
                  for r in range(rows)]
    legal = xlsx(legal_rows, strings)
    over_rows = [[r * c + 1 for c in range(25)] for r in range(L["maxCells"] // 25 + 10)]
    over = xlsx(over_rows)
    bomb = xlsx([], huge_xml=(b'<row><c><v>1</v></c></row>' * 4096, (L["maxImportExpandedBytes"] // (26 * 4096)) * 3))
    liar = lie_about_size(xlsx([], huge_xml=(b'<row><c><v>2</v></c></row>' * 4096, (L["maxImportExpandedBytes"] // (26 * 4096)) * 2)),
                          "xl/worksheets/sheet1.xml", 4096)
    failures.check("control: the largest CSV is exactly maxImportBytes", len(biggest) == L["maxImportBytes"])
    failures.check("control: the legal XLSX is within maxImportBytes", len(legal) <= L["maxImportBytes"], len(legal))
    failures.check("control: the bomb is small", len(bomb) <= L["maxImportBytes"], len(bomb))

    def open_ok(label, data, fmt):
        def run(bridge):
            book = Book(bridge, create=False)
            done = book.call("open", {"format": fmt, "bytes": b(data)})
            if failures.check(f"{label}: opens", done.ok, done.describe()):
                stats = book.call("stats", {})
                failures.check(f"{label}: stats", stats.ok, stats.describe())
                edit = book.apply([{"ref": "A1", "input": "7"}])
                failures.check(f"{label}: an edit", edit.ok, edit.describe())
        return run

    def open_refused(label, data, fmt, codes, limit=None):
        def run(bridge):
            book = Book(bridge, create=False)
            done = book.call("open", {"format": fmt, "bytes": b(data)})
            failures.check(f"{label}: {done.code} in {codes}", done.code in codes, done.describe())
            if limit and done.code in ("ImportTooLarge", "WorkbookTooLarge"):
                failures.expect(f"{label}: details.limit", (details(done) or {}).get("limit"), limit)
            failures.expect(f"{label}: the workbook stays uncreated", book.call("inspect", {}).code, "WorkbookNotFound")
        return run

    def import_into(label, data, codes):
        def run(bridge):
            book = Book(bridge)
            done = book.call("importCsv", {"requestId": 1, "ref": "A1", "bytes": b(data)})
            if codes:
                failures.check(f"{label}: {done.code} in {codes}", done.code in codes, done.describe())
                failures.expect(f"{label}: nothing committed", (book.head() or {}).get("tx"), "0")
            else:
                failures.check(f"{label}: imports", done.ok, done.describe())
        return run

    bounded(failures, tmp, "the largest legal CSV opened", open_ok("largest CSV", biggest, "csv"))
    bounded(failures, tmp, "the largest legal CSV imported", import_into("largest CSV import", biggest, None))
    bounded(failures, tmp, "a large legal XLSX opened", open_ok("large XLSX", legal, "xlsx"))
    bounded(failures, tmp, "a CSV over maxImportBytes",
            open_refused("CSV one byte over maxImportBytes", over_bytes, "csv", {"ImportTooLarge"}, "maxImportBytes"))
    bounded(failures, tmp, "a CSV import over maxImportBytes", import_into("importCsv over maxImportBytes", over_bytes,
                                                                          {"ImportTooLarge"}))
    bounded(failures, tmp, "an XLSX over maxImportBytes",
            open_refused("XLSX over maxImportBytes", legal + bytes(L["maxImportBytes"] - len(legal) + 1), "xlsx",
                         {"ImportTooLarge"}, "maxImportBytes"))
    bounded(failures, tmp, "a CSV over maxCells", open_refused("CSV over maxCells", many, "csv", {"WorkbookTooLarge"}, "maxCells"))
    bounded(failures, tmp, "a CSV import over maxCells", import_into("importCsv over maxCells", many, {"WorkbookTooLarge"}))
    bounded(failures, tmp, "an XLSX over maxCells", open_refused("XLSX over maxCells", over, "xlsx", {"WorkbookTooLarge"}, "maxCells"))
    bounded(failures, tmp, "an expanding XLSX", open_refused("an XLSX expanding past maxImportExpandedBytes", bomb, "xlsx",
                                                             {"ImportTooLarge"}, "maxImportExpandedBytes"))
    bounded(failures, tmp, "an XLSX lying about its size",
            open_refused("an XLSX whose headers understate its size", liar, "xlsx", {"ImportTooLarge", "InvalidXlsx"}))


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with serving(tmp / "run", state=tmp / "state") as (bridge, server):
            with failures.guard("importCsv"):
                equivalence(failures, bridge)
            with failures.guard("importCsv exactly once"):
                exactly_once(failures, bridge)
            with failures.guard("importCsv refusals"):
                refusals(failures, bridge)
        with failures.guard("import limits"):
            limits(failures, tmp)
    return failures.report("imports")


if __name__ == "__main__":
    sys.exit(main())
