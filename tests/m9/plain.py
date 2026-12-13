"""M9 plain fork bugs from the XLSX hunt (CHIS-80/CHIS-85): export meaning, calc
settings, FORMULATEXT of a pinned cell and importer output on stdout.

Each check runs on the native release session API and on the production WASM
on Node. Expected values are Excel's and the authored meaning, never the
candidate's own pre-export answer alone."""

import re
import sys
import tempfile
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/m8"))
from hosts import DEFAULTS, Peer  # noqa: E402

MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
ONE = ["number", "3ff0000000000000"]
TWO = ["number", "4000000000000000"]
THREE = ["number", "4008000000000000"]


def apply(peer, handle, **inputs):
    edits = [{"ref": ref, "input": text} for ref, text in inputs.items()]
    return peer.call("apply", handle=handle, edits=edits, **DEFAULTS)


def value(peer, handle, ref):
    return peer.call("read", handle=handle, ref=ref, limit=1, formulas=False)["values"][0][0]


def created(peer, **inputs):
    handle = peer.call("create", **DEFAULTS)["handle"]
    apply(peer, handle, **inputs)
    return handle


def reopened(peer, handle):
    return peer.call("open", file=peer.call("export", handle=handle), **DEFAULTS)["handle"]


def rewrite(data, edit):
    """Copy an XLSX, passing each part through edit(name, bytes) -> bytes, plus extra parts."""
    out = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(out, "w") as target:
        names = source.namelist()
        for part in names:
            target.writestr(part, edit(part, source.read(part)))
        for part, entry in edit(None, None) or ():
            target.writestr(part, entry)
    return out.getvalue()


def implicit_intersection(peer):
    """CHIS-80 6cc2dfc: export dropped @, turning a scalar sum of 1 into 3."""
    for formula, want in (("=SUM(ABS(@{1,2}))", ONE), ("=SUM(ABS({1,2}))", THREE)):
        h = created(peer, A1=formula)
        before, after = value(peer, h, "A1"), value(peer, reopened(peer, h), "A1")
        yield f"{formula} live", before, want
        yield f"{formula} after export and reopen", after, want


def filtered_table(peer):
    h = created(peer, A1="Amount", A2="5", A3="2", A4="=SUBTOTAL(9,A2:A3)", A5="=SUBTOTAL(109,A2:A3)")

    def edit(part, entry):
        if part is None:
            return [("xl/worksheets/_rels/sheet1.xml.rels",
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Id="rId1" Target="../tables/table1.xml" '
                     'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/table"/>'
                     "</Relationships>"),
                    ("xl/tables/table1.xml",
                     '<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                     'id="1" name="Sales" displayName="Sales" ref="A1:A3" totalsRowShown="0">'
                     '<autoFilter ref="A1:A3"><filterColumn colId="0"><filters><filter val="2"/>'
                     '</filters></filterColumn></autoFilter><tableColumns count="1">'
                     '<tableColumn id="1" name="Amount"/></tableColumns></table>')]
        if part == "xl/worksheets/sheet1.xml":
            assert b'<row r="2"' in entry and b"</worksheet>" in entry
            entry = entry.replace(b'<row r="2"', b'<row r="2" hidden="1"').replace(
                b"</worksheet>", b'<tableParts count="1"><tablePart r:id="rId1"/></tableParts></worksheet>')
            if b'xmlns:r=' not in entry:
                entry = entry.replace(b"<worksheet ", b'<worksheet xmlns:r="http://schemas.openxmlformats.org/'
                                      b'officeDocument/2006/relationships" ', 1)
        if part == "[Content_Types].xml":
            entry = entry.replace(b"</Types>", b'<Override PartName="/xl/tables/table1.xml" ContentType="'
                                  b'application/vnd.openxmlformats-officedocument.spreadsheetml.table+xml"/></Types>')
        return entry

    return rewrite(peer.call("export", handle=h), edit)


def filtered_subtotal(peer):
    """CHIS-80 93e4ffc: a filtered table's SUBTOTAL counted the hidden row after export."""
    h = peer.call("open", file=filtered_table(peer), **DEFAULTS)["handle"]
    again = reopened(peer, h)
    for ref in ("A4", "A5"):
        yield f"filtered SUBTOTAL {ref} live", value(peer, h, ref), TWO
        yield f"filtered SUBTOTAL {ref} after export and reopen", value(peer, again, ref), TWO


CALC = {"iterate": {"1", "true"}, "iterateCount": {"50"}, "iterateDelta": {"0.0001", "1E-4", "1e-4"}}


def calc_settings(peer):
    """CHIS-85 F7: export dropped calcPr iterate, iterateCount and iterateDelta."""
    h = created(peer, A1="1")

    def edit(part, entry):
        if part == "xl/workbook.xml":
            entry = re.sub(rb"<calcPr\b[^>]*/>", b"", entry)
            calc = b'<calcPr calcId="191029" iterate="1" iterateCount="50" iterateDelta="0.0001"/>'
            entry = entry.replace(b"</workbook>", calc + b"</workbook>")
        return entry

    source = rewrite(peer.call("export", handle=h), edit)
    exported = peer.call("export", handle=peer.call("open", file=source, **DEFAULTS)["handle"])
    with ZipFile(BytesIO(exported)) as z:
        workbook = z.read("xl/workbook.xml").decode()
    tag = re.search(r"<calcPr\b[^>]*>", workbook)
    attributes = dict(re.findall(r'(\w+)="([^"]*)"', tag.group(0))) if tag else {}
    for name, accepted in CALC.items():
        got = attributes.get(name)
        yield f"exported calcPr {name}", got, got if got in accepted else f"one of {sorted(accepted)}"


def formulatext_of_pinned(peer):
    """CHIS-85 F1 (1ffcd98): M5 keeps the authored formula of a pinned member."""
    h = created(peer, A1="=A1+1", B1="=FORMULATEXT(A1)", C1="=B2+1", D1="=FORMULATEXT(C1)")
    yield "FORMULATEXT of the self-cycle A1", value(peer, h, "B1"), ["text", "=A1+1"]
    yield "FORMULATEXT of the acyclic twin C1", value(peer, h, "D1"), ["text", "=B2+1"]
    yield "the pinned member itself", value(peer, h, "A1"), ["error", "#CIRC!"]


def importer_stdout(peer):
    """CHIS-85 F12: the native importer printed to stdout on a formula cell without <v>,
    corrupting the JSON-lines framing. Our own export writes such cells for #CIRC! pins."""
    h = created(peer, A1="=A1+1", B1="=1+1")

    def edit(part, entry):
        if part == "xl/worksheets/sheet1.xml":
            entry = re.sub(rb"<v>[^<]*</v>", b"", entry)
        return entry

    for label, data in (("pinned export", peer.call("export", handle=h)),
                        ("formulas without cached values", rewrite(peer.call("export", handle=h), edit))):
        try:
            again = peer.call("open", file=data, **DEFAULTS)["handle"]
            got = value(peer, again, "B1")
        except Exception as error:  # a non-JSON line breaks the session transport
            got = f"transport broken: {str(error).splitlines()[0][:160]}"
            yield f"open {label}", got, TWO
            return
        yield f"open {label}: B1", got, TWO


CHECKS = (implicit_intersection, filtered_subtotal, calc_settings, formulatext_of_pinned, importer_stdout)


def main():
    if not MODULE.is_file():
        raise SystemExit(f"M9 plain checks need {MODULE} (scripts/verify-m9.sh builds it)")
    failures = total = 0
    for kind in ("native", "node"):
        for check in CHECKS:
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    with Peer(kind, Path(tmp) / kind, MODULE) as peer:
                        results = list(check(peer))
                except Exception as error:
                    results = [(check.__name__, f"host failed: {str(error).splitlines()[0][:200]}", "an answer")]
            for label, got, want in results:
                total += 1
                if got != want:
                    failures += 1
                    print(f"M9 FAIL {kind} {check.__name__}: {label}: got {got}, expected {want}")
    print(f"M9 plain fixes: {failures}/{total} checks failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
