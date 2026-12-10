import base64
import hashlib
import unittest

from referee import catalogue, compact_diff, direct, semantic, wire


class RefereeTest(unittest.TestCase):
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
