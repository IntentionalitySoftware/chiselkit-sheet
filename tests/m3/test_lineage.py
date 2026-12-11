"""Referee self-checks. These are not candidate-vs-oracle differential tests."""

import struct
import unittest

from lineage import Referee, direct_graph, parse, proofs


def num(n):
    return ["number", struct.pack(">d", n).hex()]


def row(addr, raw, value, formula=False):
    return [*addr, raw, value, formula]


def node(addr, value, formula=None, reads=(), tx=None):
    return dict(cell=addr, value=value, formula=formula, reads=list(reads), last_tx=tx)


class LineageTests(unittest.TestCase):
    def test_stored_identity_verbatim_formula_and_order(self):
        a, b, root = [11, 3, 2], [2, 1, 1], [1, 1, 1]
        loc = [[1, "Sheet1"], [11, "B's desk"], [2, "Outputs"]]
        raw_a, raw_b, raw_root = "'=1", "-'B''s desk'!B3", "= Outputs!A1 & 'B''s desk'!$B3 "
        records = [row(a, raw_a, ["text", "=1"]), row(b, raw_b, ["error", "#VALUE!"], True),
                   row(root, raw_root, ["error", "#VALUE!"], True)]
        targets = [b, root]
        s = dict(sheets=loc, names=[], steps=[dict(cells=[r[:4] for r in records], targets=targets)])
        got, = proofs(s, [dict(cells=records)])
        expected_a = node(a, ["text", "=1"], tx=1)
        expected_b = node(b, ["error", "#VALUE!"], raw_b, [a])
        expected_root = node(root, ["error", "#VALUE!"], raw_root, [b, a])
        self.assertEqual(got, [dict(target=b, nodes=[expected_b, expected_a]),
                               dict(target=root, nodes=[expected_root, expected_b, expected_a])])

    def test_tx_follows_writes_not_value_changes_or_enumerated_cells(self):
        a, clear, never = [1, 1, 1], [1, 2, 1], [1, 3, 1]
        targets = [a, clear, never]
        s = {"sheets": [[1, "Sheet1"]], "names": [], "steps": [
            {"cells": [[*a, "0"], [*clear, "5"]], "targets": targets},
            {"cells": [[*clear, ""], [*a, "9"], [*a, "0"]], "targets": targets},
            {"cells": [], "targets": targets},
            {"cells": [[*clear, ""]], "targets": targets}]}
        live = row(a, "0", num(0))
        states = [{"cells": [live, row(clear, "5", num(5))]}, *[{"cells": [live]} for _ in range(3)]]
        ps = proofs(s, states)
        self.assertEqual([[p["nodes"][0]["last_tx"] for p in step] for step in ps],
                         [[1, 1, None], [2, 2, None], [2, 2, None], [2, 4, None]])
        self.assertEqual(ps[-1][1]["nodes"], [node(clear, ["blank"], tx=4)])
        self.assertEqual(ps[-1][2]["nodes"], [node(never, ["blank"])])

    def test_dynamic_parsing_uses_snapshot_values_and_omits_structural_anchors(self):
        s = {"sheets": [[1, "Sheet1"], [9, "Data"]], "names": [["Bench", "Data!$D$5:$D$6"]]}
        knob, ptr, flag, output = (1, 1, 1), (1, 2, 1), (1, 3, 1), (9, 8, 8)
        raw = '=IF(ABS(Sheet1!A3)>1,SUM(B2:OFFSET(B1,Sheet1!A1,1),Bench),INDIRECT(Sheet1!A2))'

        def context(k, boolean):
            return Referee(s, {"cells": [row(knob, f"={k - 1}+1", num(k), True),
                                         row(ptr, '="Data!C9"', ["text", "Data!C9"], True),
                                         row(flag, "=-2" if boolean else "=0", num(-2 if boolean else 0), True),
                                         row(output, raw, num(99), True)]})

        f = context(2, True)
        rect = {(9, 2, 2), (9, 2, 3), (9, 3, 2), (9, 3, 3)}
        names = {(9, 5, 4), (9, 6, 4)}
        self.assertEqual(f.direct(output), {knob, flag} | rect | names)
        self.assertEqual(f.sum_ranges[output], [((9, 2, 2), (9, 3, 3)), ((9, 5, 4), (9, 6, 4))])
        self.assertEqual(context(3, True).direct(output),
                         {knob, flag, (9, 4, 2), (9, 4, 3)} | rect | names)
        self.assertEqual(context(3, False).direct(output), {flag, ptr, (9, 9, 3)})

    def test_cycle_is_finite_even_without_any_oracle_error(self):
        a, b, tx = [1, 1, 1], [1, 1, 2], [1, 1, 3]
        cells = [row(a, "=B1+C1", num(0), True), row(b, "+A1", num(1), True)]
        s = dict(sheets=[[1, "Sheet1"]], names=[], steps=[dict(cells=[r[:4] for r in cells], targets=[b])])
        got = proofs(s, [dict(cells=cells)])
        self.assertEqual(got[0][0]["nodes"],
                         [node(a, num(0), "=B1+C1", [b, tx]), node(b, num(1), "+A1", [a]),
                          node(tx, ["blank"])])

    def test_spill_child_loses_and_recovers_leaf_ownership(self):
        a, child, n = [1, 1, 1], [1, 2, 1], [1, 1, 2]
        s = dict(sheets=[[1, "Sheet1"]], names=[], steps=[
            dict(cells=[[*a, "=SEQUENCE(B1)"], [*child, ""], [*n, "2"]], targets=[child]),
            dict(cells=[[*n, "1"]], targets=[child])])
        anchor = row(a, "=SEQUENCE(B1)", num(1), True)
        states = [dict(cells=[anchor, row(child, None, num(2)), row(n, "2", num(2))], spills=[[child, a]]),
                  dict(cells=[anchor, row(n, "1", num(1))], spills=[])]
        self.assertEqual(direct_graph(s, states[0]),
                         {tuple(a): {tuple(n)}, tuple(child): {tuple(a)}})
        ps = proofs(s, states)
        self.assertEqual(ps[0][0]["nodes"],
                         [node(a, num(1), "=SEQUENCE(B1)", [n]), node(n, num(2), tx=1),
                          node(child, num(2), reads=[a])])
        self.assertEqual(ps[1][0]["nodes"], [node(child, ["blank"], tx=1)])

    def test_parser_rejects_unsupported_syntax(self):
        for source in ("=", "=A1 B2", "=SUM(A1", "=SUM(A1:B2)#"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                parse(source)
        self.assertEqual(parse("=-$A1+B$4^2")[2], ("un", "-", ("ref", None, "$A1")))
        self.assertEqual(parse("=#CIRC!"), ("lit", "error", "#CIRC!"))


if __name__ == "__main__":
    unittest.main()
