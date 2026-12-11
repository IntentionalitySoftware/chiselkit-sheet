"""Self-check the structural referee and rejection of near-miss flag reports."""

import unittest

from integrity import (
    CYCLE, ORPHAN, OVERRIDE, _cases, _components, _flag, _holes, _ordered,
    _orphan_rows, _template, assert_campaign, assert_silent_tamper,
)
from static_graph import static_graph


class StaticGraphTests(unittest.TestCase):
    def graph(self, formula, names=(), **fields):
        self.s, self.t = 31, 7
        self.root = (self.s, 20, 20)
        scenario = {"names": names, "sheets": [[self.s, "Home"], [self.t, "Desk"]]}
        cells = [[s, r, c, "1", ["number", "3ff0000000000000"], False]
                 for s in (self.s, self.t) for r in range(1, 5) for c in range(1, 8)]
        cells.append([*self.root, formula, ["error", "#CIRC!"], True])
        return static_graph(scenario, {"cells": cells, **fields})

    def test_mentions_all_branches_metadata_and_dynamic_arguments_but_not_targets(self):
        graph, sums = self.graph(
            '=IF(ISFORMULA(D1),SUM(OFFSET(B1,A1,0)),SUM(INDIRECT("Desk!E2"),COLUMN(F1)))')
        self.assertEqual(graph, {self.root: {(self.s, 1, c) for c in (1, 2, 4, 6)}})
        self.assertEqual(sums, {})

    def test_concrete_sum_alternatives_and_nested_sums_do_not_include_selectors(self):
        graph, sums = self.graph(
            '=SUM(CHOOSE(A1,IF(B1,Block,C2),INDIRECT("G1"),D1*E1),IF(F1,17,SUM(G2)))',
            [["Block", "Alias"], ["Alias", "Desk!B3:A2"]])
        t, s = self.t, self.s
        self.assertEqual(graph[self.root], {(s, 1, c) for c in (1, 2, 4, 5, 6)}
                         | {(s, 2, 3), (s, 2, 7)}
                         | {(t, r, c) for r in (2, 3) for c in (1, 2)})
        self.assertEqual(sums[self.root], {((t, 2, 1), (t, 3, 2)),
                                           ((s, 2, 3), (s, 2, 3)), ((s, 2, 7), (s, 2, 7))})

    def test_static_sum_boundary_survives_a_scalar_sibling(self):
        graph, sums = self.graph("=SUM(IF(A1,B1,17))")
        a, b = (self.s, 1, 1), (self.s, 1, 2)
        self.assertEqual(graph[self.root], {a, b})
        self.assertEqual(sums[self.root], {(b, b)})

    def test_dynamic_range_endpoint_has_no_manufactured_interior(self):
        graph, sums = self.graph("=SUM(A1:OFFSET(C3,D1,0))")
        self.assertEqual(graph[self.root], {(self.s, 1, 1), (self.s, 3, 3), (self.s, 1, 4)})
        self.assertEqual(sums, {})

    def test_let_lambda_shadowing_and_free_names_in_named_bodies(self):
        names = [["rate", "Desk!F1"], ["alias", "rate"], ["plain", "Desk!E1"],
                 ["frozen", "Desk!G1"], ["fun", "LAMBDA(rate,rate+plain+D1)"]]
        graph, _ = self.graph(
            "=LET(frozen,A1,rate,B1,ignored,fun(frozen),LAMBDA(plain,rate+plain+alias+C1))",
            names)
        self.assertEqual(graph[self.root], {(self.s, 1, c) for c in (1, 2, 3, 4)}
                         | {(self.t, 1, 5), (self.t, 1, 6)})
        graph, _ = self.graph("=LET(rate,rate+A1,LAMBDA(rate,rate+B1))", names)
        self.assertEqual(graph[self.root], {(self.s, 1, 1), (self.s, 1, 2), (self.t, 1, 6)})

    def test_book_name_cycles_terminate_but_keep_concrete_free_refs(self):
        graph, _ = self.graph("=Outer", [["Outer", "Inner+B1"], ["Inner", "Outer+A1"]])
        self.assertEqual(graph[self.root], {(self.s, 1, 1), (self.s, 1, 2)})

    def test_spill_observations_do_not_add_edges_and_unparsed_formulas_do_not_scan_text(self):
        graph, sums = self.graph("=B1", spills=[[(31, 1, 2), (31, 20, 20)]])
        self.assertEqual(graph, {self.root: {(self.s, 1, 2)}})
        self.assertEqual(sums, {})
        self.assertEqual(self.graph("=Desk!A1 + broken?", parse_errors=[[31, 20, 20]]), ({}, {}))

    def test_full_grid_rectangle_projects_onto_authored_nodes_without_expanding_grid(self):
        graph, sums = self.graph("=SUM(A1:XFD1048576)")
        self.assertEqual(graph[self.root], {self.root, (self.s, 1048576, 16384)}
                         | {(self.s, r, c) for r in range(1, 5) for c in range(1, 8)})
        self.assertEqual(sums[self.root], {((self.s, 1, 1), (self.s, 1048576, 16384))})


class IntegrityTests(unittest.TestCase):
    def test_iterative_scc_partitions_exact_members(self):
        chain = {(1, r, 1): {(1, r + 1, 1)} for r in range(1, 12_001)}
        x, y, z, w = (1, 12_000, 1), (93, 1, 1), (1, 888, 1), (2, 1, 1)
        chain[x].add(y)
        chain[y] = {x, w}
        chain[w] = {w}
        chain[z].add(w)
        self.assertEqual(set(_components(chain)), {tuple(sorted((x, y))), (w,)})

    def test_copy_key_preserves_qualifiers_anchors_and_constants(self):
        here, there = (1, 10, 5), (1, 20, 8)
        first = '''=SUM('Ledger 2'!D$2:D9,$B9,$A$1,GlobalRate)'''
        copy = '''=sum('ledger 2'!G$2:G19,$B19,$A$1,globalrate)'''
        self.assertEqual(_template(first, here), _template(copy, there))
        for before, after in [
            ("G$2", "G2"), ("G19", "G9"), ("$B19", "B19"),
            ("$A$1", "$B$1"), ("ledger 2", "ledger 3"), ("globalrate", "other"),
        ]:
            self.assertNotEqual(_template(first, here), _template(copy.replace(before, after), there))
        self.assertNotEqual(_template('="A10"', here), _template('="D20"', there))

    def test_holes_exclude_blank_and_spill_even_with_numeric_results(self):
        formula = ["=1", ["number", "3ff0000000000000"], True]
        for raw in (None, ""):
            cells = {(1, 1, 1): formula, (1, 3, 1): formula,
                     (1, 2, 1): [raw, ["number", "3ff0000000000000"], False]}
            self.assertEqual(_holes(cells, lambda _: "one"), set())

    def test_orphan_group_uses_only_numeric_authored_literals_and_global_inbound(self):
        a, b, text, anchor, child = [(7, 3, c) for c in range(2, 7)]
        f, other = (2, 1, 1), (94, 2, 9)
        number = ["number", "4000000000000000"]
        entries = {a: ["2", number, False], b: ["2", number, False],
                   text: ["'2", ["text", "2"], False], anchor: ["=2", number, True],
                   child: [None, number, False], (7, 3, 1): ["2", number, False]}
        rect = ((7, 4, 2), (7, 4, 6))
        sums = {f: [rect, rect], other: [rect]}
        self.assertEqual(_orphan_rows(entries, {}, sums), {(a, b)})
        self.assertEqual(_orphan_rows(entries, {other: {b}}, sums), set())

    def test_labeled_campaign_rejects_missing_extra_unsorted_and_merged(self):
        for name, _, labels in _cases():
            wanted = [_ordered(report) for report in labels]
            assert_campaign(name, wanted)
            self.assertEqual(wanted[0], [])
            for index, report in enumerate(wanted):
                def reject(altered):
                    changed = wanted.copy()
                    changed[index] = altered
                    with self.assertRaises(AssertionError):
                        assert_campaign(name, changed)
                reject(report + [_flag(CYCLE, (9, 1, 1))])
                if report:
                    reject(report[1:])
                if len(report) > 1:
                    reject(list(reversed(report)))
                    reject([_flag(ORPHAN, *(c for f in report for c in f["cells"]))])

    def test_silent_requires_both_formula_identity_and_unchanged_number_bits(self):
        a = [1, 2, 3]
        n = ["number", "3ff0000000000000"]
        flags = [_flag(OVERRIDE, a)]
        before = {"cells": [[*a, "=1", n, True]]}
        good = {"cells": [[*a, "1", n, False]]}
        assert_silent_tamper(before, good, flags)
        for raw, value, stored in [("=1", n, True), (None, n, False),
                                   ("1", ["number", "3ff0000000000001"], False)]:
            with self.assertRaises(AssertionError):
                assert_silent_tamper(before, {"cells": [[*a, raw, value, stored]]}, flags)


if __name__ == "__main__":
    unittest.main()
