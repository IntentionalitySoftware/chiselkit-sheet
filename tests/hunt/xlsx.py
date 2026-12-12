"""Excel compatibility witnesses, outside the M5/M8 gates. Run after --m8-only."""

import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/m8"))
from hosts import DEFAULTS, Peer

MODULE = Path(os.environ.get("HUNT_WASM", ROOT / "target/m5/wasm/tier3_xlsx.wasm"))


def apply(peer, handle, **inputs):
    edits = [{"ref": address, "input": text} for address, text in inputs.items()]
    return peer.call("apply", handle=handle, edits=edits, **DEFAULTS)


def filtered_table(peer):
    h = peer.call("create", **DEFAULTS)["handle"]
    apply(peer, h, A1="Amount", A2="5", A3="2", A4="=SUBTOTAL(9,A2:A3)", A5="=SUBTOTAL(109,A2:A3)")
    data = peer.call("export", handle=h)
    out = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(out, "w") as target:
        for part in source.namelist():
            entry = source.read(part)
            if part == "xl/worksheets/sheet1.xml":
                entry = entry.replace(b'<row r="2"', b'<row r="2" hidden="1"').replace(
                    b"</worksheet>",
                    b'<tableParts count="1"><tablePart r:id="rId1"/></tableParts></worksheet>',
                )
            if part == "[Content_Types].xml":
                entry = entry.replace(
                    b"</Types>",
                    b'<Override PartName="/xl/tables/table1.xml" ContentType="application/'
                    b'vnd.openxmlformats-officedocument.spreadsheetml.table+xml"/></Types>',
                )
            target.writestr(part, entry)
        target.writestr(
            "xl/worksheets/_rels/sheet1.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="../tables/table1.xml" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/table"/>'
            "</Relationships>",
        )
        target.writestr(
            "xl/tables/table1.xml",
            '<table xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'id="1" name="Sales" displayName="Sales" ref="A1:A3" totalsRowShown="0">'
            '<autoFilter ref="A1:A3"><filterColumn colId="0"><filters><filter val="2"/>'
            '</filters></filterColumn></autoFilter><tableColumns count="1">'
            '<tableColumn id="1" name="Amount"/></tableColumns></table>',
        )
    return out.getvalue()


class ExcelCases(unittest.TestCase):
    def hosts(self):
        for kind in ("native", "node"):
            with tempfile.TemporaryDirectory() as tmp, Peer(kind, Path(tmp) / kind, MODULE) as peer:
                yield peer

    def test_filtered_subtotal(self):
        for peer in self.hosts():
            h = peer.call("open", file=filtered_table(peer), **DEFAULTS)["handle"]
            data = peer.call("export", handle=h)
            new = peer.call("open", file=data, **DEFAULTS)["handle"]
            for ref in ("A5", "A4"):
                with self.subTest(host=peer.kind, ref=ref):
                    before = peer.call("read", handle=h, ref=ref, limit=1, formulas=True)
                    self.assertEqual(before["values"], [[["number", "4000000000000000"]]])
                    after = peer.call("read", handle=new, ref=ref, limit=1, formulas=True)
                    self.assertEqual(after, before)

    def test_intersection_survives_export(self):
        for peer in self.hosts():
            for formula, bits in (
                ("=SUM(ABS({1,2}))", "4008000000000000"),
                ("=SUM(ABS(@{1,2}))", "3ff0000000000000"),
            ):
                with self.subTest(host=peer.kind, formula=formula):
                    h = peer.call("create", **DEFAULTS)["handle"]
                    apply(peer, h, A1=formula)
                    before = peer.call("read", handle=h, ref="A1", limit=1, formulas=True)
                    self.assertEqual(before["values"], [[["number", bits]]])
                    data = peer.call("export", handle=h)
                    new = peer.call("open", file=data, **DEFAULTS)["handle"]
                    after = peer.call("read", handle=new, ref="A1", limit=1, formulas=True)
                    self.assertEqual(after, before)

    def test_static_mentions(self):
        for peer in self.hosts():
            for ref in ("B1", "A1"):
                for formula, expected in (
                    (f'=CHOOSE(2,{ref},"live")', ["text", "live"]),
                    (f'=CELL("col",{ref}:C1)', ["number", "4000000000000000" if ref == "B1" else "3ff0000000000000"]),
                    (f"=FORMULATEXT({ref})", ["text", "=1" if ref == "B1" else "=FORMULATEXT(A1)"]),
                ):
                    with self.subTest(host=peer.kind, formula=formula):
                        h = peer.call("create", **DEFAULTS)["handle"]
                        apply(peer, h, A1=formula, B1="=1")
                        result = peer.call("read", handle=h, ref="A1", limit=1, formulas=False)
                        self.assertEqual(result["values"], [[expected]])

    def test_switch_gated_cycles(self):
        cells = {
            "A1": "No",
            "A2": '=IF(A1="Yes",A3*0.1,0)',
            "A3": "=(1000-A2)/10",
            "A4": "=A3*2",
            "B1": '=IF(A1="Yes",5,B2+1)',
            "B2": '=IF(A1="Yes",B1*2,3)',
            "C2": '=IF(A1="Yes",7,0)',
            "C3": "=(1000-C2)/10",
        }
        cases = (
            ("C3", "4059000000000000"),
            ("A3", "4059000000000000"),
            ("A4", "4069000000000000"),
            ("B1", "4010000000000000"),
            ("B2", "4008000000000000"),
        )
        for peer in self.hosts():
            h = peer.call("create", **DEFAULTS)["handle"]
            apply(peer, h, **cells)
            for ref, bits in cases:
                with self.subTest(host=peer.kind, ref=ref):
                    result = peer.call("read", handle=h, ref=ref, limit=1, formulas=False)
                    self.assertEqual(result["values"], [[["number", bits]]])

    def test_formulatext_of_cycle_member(self):
        for peer in self.hosts():
            h = peer.call("create", **DEFAULTS)["handle"]
            apply(peer, h, A1="=A1+1", B1="=FORMULATEXT(A1)", C1="=B2+1", D1="=FORMULATEXT(C1)")
            for ref, text in (("D1", "=B2+1"), ("B1", "=A1+1")):
                with self.subTest(host=peer.kind, ref=ref):
                    result = peer.call("read", handle=h, ref=ref, limit=1, formulas=False)
                    self.assertEqual(result["values"], [[["text", text]]])

    def test_final_subtraction_cancels_to_zero(self):
        for peer in self.hosts():
            h = peer.call("create", **DEFAULTS)["handle"]
            apply(peer, h, A1="=1*(0.5-0.4-0.1)", B1="=0.5-0.4-0.1")
            for ref, bits in (("A1", "bc80000000000000"), ("B1", "0000000000000000")):
                with self.subTest(host=peer.kind, ref=ref):
                    result = peer.call("read", handle=h, ref=ref, limit=1, formulas=False)
                    self.assertEqual(result["values"], [[["number", bits]]])

    def test_offset_negative_width(self):
        for peer in self.hosts():
            h = peer.call("create", **DEFAULTS)["handle"]
            apply(peer, h, A1="2", B1="=SUM(OFFSET(A1,0,0,1,1))", C1="=SUM(OFFSET(A1,0,0,1,-1))")
            for ref in ("B1", "C1"):
                with self.subTest(host=peer.kind, ref=ref):
                    result = peer.call("read", handle=h, ref=ref, limit=1, formulas=False)
                    self.assertEqual(result["values"], [[["number", "4000000000000000"]]])


if __name__ == "__main__":
    unittest.main()
