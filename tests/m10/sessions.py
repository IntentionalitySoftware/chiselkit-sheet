"""M10 E1: every session method over the binding agrees exactly with the M8
library on the same build (docs/contracts/m10.md §4), XLSX and CSV open,
export reopened, lastEdited provenance, and reads that never move the head."""

import sys
import tempfile
from pathlib import Path

from common import HOST, LATER, ROOT, Failures, build, ctx, b, f64, new_workbook, session, short, unbytes
from reference import Reference

LOAD, EDIT = HOST["load"], HOST["edit"]
FIXTURE = ROOT / "tests/m8/fixtures/revenue-v1.xlsx"
DANA = {"kind": "person", "id": "user_dana", "label": 'Dana "D" Ünal ✓'}
BOT = {"kind": "agent", "id": "agent_release", "label": "Release bot"}
GRANT = {"kind": "grant", "id": "pin_42", "label": "Kiosk"}
BATCHES = [
    (DANA, [{"ref": "A1", "input": "1"}, {"ref": "A2", "input": "2.5"}, {"ref": "A3", "input": "=A1+A2"},
            {"ref": "B1", "input": "text"}, {"ref": "B2", "input": "=RAND()"}, {"ref": "C1", "input": "=NOW()"},
            {"ref": "D1", "input": "8%"}, {"ref": "E1", "input": "=1/0"}, {"ref": "F1", "input": "TRUE"},
            {"ref": "Sheet1!$C$3", "input": "=A3*2"}]),
    (BOT, [{"ref": "A1", "input": "10"}, {"ref": "G5", "input": "=SUM(A1:A3)"}, {"ref": "A1", "input": "11"}]),
    (GRANT, [{"ref": "A2", "input": ""}]),
    (DANA, []),
]
CSV = ('\ufeffname,qty,price,total\r\n"Widget, large",3,2.5,=B2*C2\r\nGadget,4,,=B3*C3\n'
       '"multi\nline","""quoted""",1e3,=SUM(D2:D3)\n,,,\nx,8%,TRUE').encode()
CSV_FIELDS = [["name", "qty", "price", "total"], ["Widget, large", "3", "2.5", "=B2*C2"],
              ["Gadget", "4", "", "=B3*C3"], ["multi\nline", '"quoted"', "1e3", "=SUM(D2:D3)"],
              ["", "", "", ""], ["x", "8%", "TRUE"]]


def a1(row, col):
    name = ""
    col += 1
    while col:
        col, rem = divmod(col - 1, 26)
        name = chr(65 + rem) + name
    return f"{name}{row + 1}"


def same(failures, label, hosted, expected, *, tx=None):
    if not hosted.ok:
        failures.append(f"{label}: {hosted.describe()}")
        return
    value = dict(hosted.value)
    if hosted.method == "apply":
        # M11 adds exactly these apply keys (checked by the M11 gate); M10's keys stay exact.
        later = set(value) - {"tx", "diff"}
        failures.check(f"{label}: apply keys beyond M10 are M11's", later in (set(), set(LATER["applyValueKeys"])),
                       sorted(later))
        for key in later:
            value.pop(key)
    if tx is not None:
        failures.expect(f"{label} head tx", value.pop("tx", None), tx)
    failures.expect(label, value, expected)


def refusal(failures, label, hosted, reference, code):
    failures.expect(f"{label} (hosted)", hosted.code, code)
    failures.expect(f"{label} (M8 library)", reference, {"error": code})


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp, Reference() as ref:
        bridge, server = session(Path(tmp))
        try:
            book = new_workbook()
            created = bridge.call("create", ctx(book, actor=DANA), {})
            handle = ref.ok({"op": "create", **LOAD})["handle"]
            failures.check("create", created.ok and created.value.get("tx") == "0"
                           and isinstance(created.value.get("engine"), str), created.describe())
            for i, (actor, edits) in enumerate(BATCHES, 1):
                hosted = bridge.call("apply", ctx(book, actor=actor), {"requestId": i, "edits": edits})
                expected = ref.ok({"op": "apply", "handle": handle, "edits": edits, **EDIT})
                same(failures, f"apply batch {i} diff", hosted, {"diff": expected["diff"]}, tx=str(i))
                if hosted.ok:
                    failures.expect(f"apply batch {i} diff.tx_id", hosted.value["diff"]["tx_id"], hosted.value["tx"])
            head = str(len(BATCHES))
            for ref_text, formulas in (("A1:G5", True), ("A:A", False), ("Sheet1!B1:C3", True), ("H9", True)):
                payload = {"ref": ref_text, "formulas": formulas}
                same(failures, f"read {ref_text}", bridge.call("read", ctx(book), payload),
                     ref.ok({"op": "read", "handle": handle, "ref": ref_text, "limit": 10000, "formulas": formulas}),
                     tx=head)
            same(failures, "read default limit and formulas", bridge.call("read", ctx(book), {"ref": "A1:B2"}),
                 ref.ok({"op": "read", "handle": handle, "ref": "A1:B2", "limit": 10000, "formulas": False}), tx=head)
            refusal(failures, "read over its limit", bridge.call("read", ctx(book), {"ref": "A1:A3", "limit": 2}),
                    ref.send({"op": "read", "handle": handle, "ref": "A1:A3", "limit": 2, "formulas": False}), "ReadLimitExceeded")
            same(failures, "inspect", bridge.call("inspect", ctx(book), {}), ref.ok({"op": "inspect", "handle": handle}),
                 tx=head)
            for ref_text in ("Sheet1!B2", "A:A", "$A$1:$C$3", "'Sheet1'!3:4"):
                same(failures, f"resolve {ref_text}", bridge.call("resolve", ctx(book), {"ref": ref_text}),
                     ref.ok({"op": "resolve", "handle": handle, "ref": ref_text}))
            for label, edits, code in (("range target", [{"ref": "A1:B2", "input": "1"}], "NotSingleCell"),
                                       ("missing tab", [{"ref": "Nope!A1", "input": "1"}], "MissingSheet"),
                                       ("bad reference", [{"ref": "A0", "input": "1"}], "InvalidReference"),
                                       ("501 edits", [{"ref": "Z1", "input": "1"}] * 501, "BatchLimitExceeded")):
                refusal(failures, f"apply {label}", bridge.call("apply", ctx(book), {"requestId": 900, "edits": edits}),
                        ref.send({"op": "apply", "handle": handle, "edits": edits, **EDIT}), code)
            for ref_text, code in (("Nope!A1", "MissingSheet"), ("A0", "InvalidReference"), ("NoSuchName", "MissingName")):
                refusal(failures, f"resolve {ref_text}", bridge.call("resolve", ctx(book), {"ref": ref_text}),
                        ref.send({"op": "resolve", "handle": handle, "ref": ref_text}), code)
            after = bridge.call("apply", ctx(book), {"requestId": 900, "edits": [{"ref": "H1", "input": "5"}]})
            expected = ref.ok({"op": "apply", "handle": handle, "edits": [{"ref": "H1", "input": "5"}], **EDIT})
            same(failures, "refusals use no tx and no key", after, {"diff": expected["diff"]}, tx="5")

            # lastEdited: newest transaction that wrote each cell, with its actor and recorded clock.
            def entry(tx, actor):
                return {"tx": str(tx), "clock_ms": EDIT["clock_ms"], "actor": actor}
            edited = bridge.call("lastEdited", ctx(book), {"ref": "A1:C3"})
            shape = ref.ok({"op": "read", "handle": handle, "ref": "A1:C3", "limit": 10000, "formulas": False})
            want = [[entry(2, BOT), entry(1, DANA), entry(1, DANA)],
                    [entry(3, GRANT), entry(1, DANA), None],
                    [entry(1, DANA), None, entry(1, DANA)]]
            same(failures, "lastEdited A1:C3", edited, {"rows": shape["rows"], "cols": shape["cols"], "cells": want},
                 tx="5")
            column = bridge.call("lastEdited", ctx(book), {"ref": "G:G"})
            shape = ref.ok({"op": "read", "handle": handle, "ref": "G:G", "limit": 10000, "formulas": False})
            want = [[None]] * (shape["rows"] - 1) + [[entry(2, BOT)]]
            same(failures, "lastEdited G:G has read's shape", column,
                 {"rows": shape["rows"], "cols": shape["cols"], "cells": want}, tx="5")
            failures.expect("lastEdited over its limit", bridge.call("lastEdited", ctx(book),
                                                                    {"ref": "A1:A3", "limit": 2}).code,
                            "ReadLimitExceeded")

            # export, reopened by the library, reads the same.
            exported = bridge.call("export", ctx(book), {})
            data = unbytes(exported.value.get("bytes")) if exported.ok else None
            if failures.check("export answers XLSX bytes", data and data[:4] == b"PK\x03\x04", exported.describe()):
                failures.expect("export head tx", exported.value.get("tx"), "5")
                reopened = ref.ok({"op": "open", **LOAD}, data)["handle"]
                again = ref.ok({"op": "read", "handle": reopened, "ref": "A1:H5", "limit": 10000, "formulas": True})
                live = ref.ok({"op": "read", "handle": handle, "ref": "A1:H5", "limit": 10000, "formulas": True})
                failures.expect("export reopened by M8: formulas", again["formulas"], live["formulas"])
                # Reopening evaluates a new load, so only the volatile cells (B2 RAND, C1 NOW) may differ.
                for cells in (again["values"], live["values"]):
                    cells[1][1] = cells[0][2] = "volatile"
                failures.expect("export reopened by M8: values", again["values"], live["values"])
            failures.expect("reads never move the head",
                            (bridge.call("read", ctx(book), {"ref": "A1"}).value or {}).get("tx"), "5")

            # XLSX open.
            xlsx = FIXTURE.read_bytes()
            opened_book = new_workbook()
            opened = bridge.call("open", ctx(opened_book, actor=BOT), {"format": "xlsx", "bytes": b(xlsx)})
            other = ref.ok({"op": "open", **LOAD}, xlsx)["handle"]
            failures.check("open xlsx", opened.ok and opened.value.get("tx") == "0", opened.describe())
            inspected = ref.ok({"op": "inspect", "handle": other})
            hosted_inspect = bridge.call("inspect", ctx(opened_book), {})
            if hosted_inspect.ok:
                got = dict(hosted_inspect.value)
                failures.expect("open xlsx inspect tx", got.pop("tx", None), "0")
                failures.expect("open xlsx tabs", got.get("sheets"), inspected["sheets"])
                key = lambda n: (n["name"], str(n["scope"]))
                failures.expect("open xlsx names", sorted(got.get("names", []), key=key),
                                sorted(inspected["names"], key=key))
            else:
                failures.append(f"open xlsx inspect: {hosted_inspect.describe()}")
            for name in inspected["names"][:6]:
                resolved = ref.send({"op": "resolve", "handle": other, "ref": name["name"]})
                hosted = bridge.call("resolve", ctx(opened_book), {"ref": name["name"]})
                if "ok" in resolved:
                    failures.expect(f"open xlsx resolve {name['name']}", hosted.value, resolved["ok"])
                else:
                    failures.expect(f"open xlsx resolve {name['name']}", hosted.code, resolved["error"])
            tab = inspected["sheets"][0][1].replace("'", "''")
            area = f"'{tab}'!A1:F40"
            same(failures, "open xlsx read", bridge.call("read", ctx(opened_book), {"ref": area, "formulas": True}),
                 ref.ok({"op": "read", "handle": other, "ref": area, "limit": 10000, "formulas": True}), tx="0")
            cell = f"'{tab}'!B2"
            hosted = bridge.call("apply", ctx(opened_book), {"requestId": 1, "edits": [{"ref": cell, "input": "7"}]})
            expected = ref.ok({"op": "apply", "handle": other, "edits": [{"ref": cell, "input": "7"}], **EDIT})
            same(failures, "open xlsx apply", hosted, {"diff": expected["diff"]}, tx="1")
            authored = ref.ok({"op": "read", "handle": other, "ref": f"'{tab}'!A1:A3", "limit": 10000,
                               "formulas": True})
            edited = bridge.call("lastEdited", ctx(opened_book), {"ref": f"'{tab}'!A1:A3"})
            if edited.ok:
                for r, row in enumerate(authored["values"]):
                    populated = row[0] != ["blank"] or authored["formulas"][r][0] is not None
                    want = {"tx": "0", "clock_ms": LOAD["clock_ms"], "actor": BOT} if populated else None
                    failures.expect(f"open xlsx lastEdited row {r + 1}", edited.value["cells"][r][0], want)
            else:
                failures.append(f"open xlsx lastEdited: {edited.describe()}")
            failures.expect("garbage is InvalidXlsx",
                            bridge.call("open", ctx(new_workbook()), {"format": "xlsx", "bytes": b(b"PK\x03\x04junk")}).code,
                            "InvalidXlsx")

            # CSV open is one load transaction equal to create + one apply of every nonempty field.
            csv_book = new_workbook()
            opened = bridge.call("open", ctx(csv_book, actor=GRANT), {"format": "csv", "bytes": b(CSV)})
            failures.check("open csv", opened.ok and opened.value.get("tx") == "0", opened.describe())
            twin = ref.ok({"op": "create", **LOAD})["handle"]
            edits = [{"ref": a1(r, c), "input": field} for r, row in enumerate(CSV_FIELDS)
                     for c, field in enumerate(row) if field != ""]
            ref.ok({"op": "apply", "handle": twin, "edits": edits, **EDIT})
            same(failures, "open csv read", bridge.call("read", ctx(csv_book), {"ref": "A1:E7", "formulas": True}),
                 ref.ok({"op": "read", "handle": twin, "ref": "A1:E7", "limit": 10000, "formulas": True}), tx="0")
            live = bridge.call("read", ctx(csv_book), {"ref": "D2:D4", "formulas": True})
            failures.expect("csv formulas load live, as Excel opens them (Bryce 2026-12-13)",
                            live.value and {"formulas": live.value.get("formulas"), "values": live.value.get("values")},
                            {"formulas": [["=B2*C2"], ["=B3*C3"], ["=SUM(D2:D3)"]],
                             "values": [[["number", f64(7.5)]], [["number", f64(0)]], [["number", f64(7.5)]]]})
            inspected = bridge.call("inspect", ctx(csv_book), {})
            same(failures, "open csv inspect", inspected, {"sheets": [[1, "Sheet1"]], "names": []}, tx="0")
            edited = bridge.call("lastEdited", ctx(csv_book), {"ref": "A1:D6"})
            want = [[{"tx": "0", "clock_ms": LOAD["clock_ms"], "actor": GRANT} if c < len(row) and row[c] != "" else None
                     for c in range(4)] for row in CSV_FIELDS]
            same(failures, "open csv lastEdited", edited, {"rows": 6, "cols": 4, "cells": want}, tx="0")
            for label, data, code in (("invalid UTF-8", b"a,b\n\xff\xfe,c\n", "InvalidCsv"),
                                      ("unterminated quote", b'a,"b\n', "InvalidCsv"),
                                      ("quote in an unquoted field", b'a,b"c\n', "InvalidCsv"),
                                      ("text after a closing quote", b'"a"x,b\n', "InvalidCsv"),
                                      ("too many fields", (",".join(["1"] * 16385)).encode(), "InvalidCsv"),
                                      ("a 32,768-character field", b"a," + b"x" * 32768, "CellTooLong"),
                                      ("formula nesting", ("=" + "ABS(" * 70 + "1" + ")" * 70).encode(),
                                       "FormulaNestingExceeded")):
                fresh = new_workbook()
                refused = bridge.call("open", ctx(fresh), {"format": "csv", "bytes": b(data)})
                failures.expect(f"csv {label}", refused.code, code)
                failures.expect(f"csv {label} leaves the workbook uncreated",
                                bridge.call("inspect", ctx(fresh), {}).code, "WorkbookNotFound")
            bridge.observer.merge_into(failures)
        finally:
            server.stop()
    return failures.report("sessions")


if __name__ == "__main__":
    sys.exit(main())
