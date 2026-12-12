import base64
import hashlib
import unittest

from referee import budget_error, catalogue, compact_diff, declared_replay, direct, semantic, undeclared, wire


class RefereeTest(unittest.TestCase):
    def test_declaration_uses_header_exclusive_data_and_fixed_kpi_cells(self):
        book = {"sheets": [[1, "Sheet1"]], "names": []}
        batch = [("t", [1, 71, 5, 79, ["Item", "Volume"]], (1, 7), "8"),
                 ("k", ["Result", 1, 25, 8], (), "=2/3")]
        declared, replay = declared_replay(book, [batch])
        self.assertEqual(book["names"], [])
        self.assertEqual([e for _, e in declared["names"]], ["Sheet1!$E$72:$F$79", "Sheet1!$H$25:$H$25"])
        self.assertEqual(direct(batch), direct(replay[0]))
        self.assertEqual([row[0] for row in replay[0]], ["n", "n"])

    def test_untyped_partial_or_state_changing_refusal_never_counts_as_safe(self):
        refusal = {"error": True, "detail": '{"code":"BudgetExceeded","budget":1,"required":12}'}
        budget_error(refusal, 1, 12)
        for bad in ({**refusal, "digest": "{}"}, {**refusal, "detail": "too large"},
                    {**refusal, "detail": '{"code":"BudgetExceeded","budget":true,"required":12}'}):
            with self.assertRaises(AssertionError):
                budget_error(bad, 1, 12)
        denied = {"error": True, "state": "initial", "detail": wire(
            {"code": "UndeclaredExtent", "hint": "Install a named range using with_schema; use n."})}
        undeclared(denied, "initial")
        for bad in ({**denied, "state": "mutated"}, {**denied, "diff": "{}"},
                    {**denied, "detail": '{"code":"UndeclaredExtent","hint":"invalid"}'}):
            with self.assertRaises(AssertionError):
                undeclared(bad, "initial")

    def test_facade_key_is_not_label_alone_or_a_transient_index(self):
        target = ["Growth", 97, 14, 5]
        other = ["Growth", 5, 9, 2]
        for params in ([other, target], [target, other]):
            self.assertEqual(semantic([("p", target, (), "0.05")],
                                      {"s": [[5, "Costs"], [97, "Sales"]], "p": params}),
                             [["p", "Sales", "Growth", "0.05"]])

    def test_resolve_without_ground_truth_coordinates(self):
        left, right = ["units", 27, 3, 2], ["price", 3, 9, 1]
        table = [27, 9, 4, 90, ["margin", "cost"]]
        ops = [("p", left, (), "9"), ("t", table, (1, 2), "18")]
        self.assertEqual(semantic(ops, {"s": [[27, "Ledger"], [3, "Rates"]], "p": [right, left], "t": [table]}),
                         [["p", "Ledger", "units", "9"], ["t", 0, "cost", 2, "18"]])
        self.assertEqual(direct(ops), [[27, 3, 2, "9"], [27, 12, 5, "18"]])

    def test_catalogue_rejects_loss_repetition_and_type_confusion(self):
        want = {"p": [["units", 27, 3, 2]]}
        for text in ('{"p":[]}', '{"p":[],"p":[["units",27,3,2]]}',
                     '{"p":[["units",27,3,2],["units",27,3,2]]}',
                     '{"p":[["units","27",3,2]]}', '{"p":[["units",27,3,2]],"more":0}'):
            with self.assertRaises((AssertionError, ValueError)):
                catalogue(text, want)

    def test_each_published_kpi_index_receives_its_endpoint_pair(self):
        one, two = ["number", "3ff0000000000000"], ["number", "4000000000000000"]
        digest = {"k": [["Cash", 1, 3, 2], ["Unchanged", 1, 8, 4], ["Cash / FY", 1, 3, 2]]}
        diff = compact_diff(2, [[1, 3, 2, one, two]], digest)
        self.assertEqual(diff["k"][0], [0, 2])
        self.assertEqual(base64.b64decode(diff["k"][1]), bytes.fromhex(one[1] + two[1]) * 2)
        self.assertEqual(diff["other"][0], 0)

    def test_all_moved_dependents_committed(self):
        one, two = ["number", "3ff0000000000000"], ["number", "4000000000000000"]
        moved = [[3, 7, 1, two, one], [1, 5, 4, one, two], [1, 5, 8, ["blank"], ["text", "é"]]]
        digest = {"k": [["KPI", 1, 5, 4]]}
        got = compact_diff(7, moved, digest)
        self.assertEqual(got["k"], [[0], "P/AAAAAAAABAAAAAAAAAAA=="])
        payload = ('[1,5,8,["blank"],["text","é"]]\n'
                   '[3,7,1,["number","4000000000000000"],["number","3ff0000000000000"]]\n')
        self.assertEqual(got["other"], [2, base64.b64encode(hashlib.sha256(payload.encode()).digest()).decode()])
        for forged in (moved[:-1], [[*moved[0][:3], one, two], *moved[1:]],
                       [[3, 7, 2, two, one], *moved[1:]]):
            self.assertNotEqual(wire(got), wire(compact_diff(7, forged, digest)))
        self.assertEqual(compact_diff(8, [moved[-1]], {"k": [["x", 1, 5, 8]]})["k"],
                         [[0], [[["blank"], ["text", "é"]]]])
