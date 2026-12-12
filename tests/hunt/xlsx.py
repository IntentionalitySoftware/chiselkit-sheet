"""Excel compatibility witnesses, outside the M5/M8 gates. Run after --m8-only."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/m8"))
from hosts import DEFAULTS, Peer

MODULE = Path(os.environ.get("HUNT_WASM", ROOT / "target/m5/wasm/tier3_xlsx.wasm"))


def apply(peer, handle, **inputs):
    edits = [{"ref": address, "input": text} for address, text in inputs.items()]
    return peer.call("apply", handle=handle, edits=edits, **DEFAULTS)


class ExcelCases(unittest.TestCase):
    def hosts(self):
        for kind in ("native", "node"):
            with tempfile.TemporaryDirectory() as tmp, Peer(kind, Path(tmp) / kind, MODULE) as peer:
                yield peer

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


if __name__ == "__main__":
    unittest.main()
