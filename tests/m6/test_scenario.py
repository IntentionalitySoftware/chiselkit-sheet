"""Check the external input and private ground truth boundary before building any host."""

import unittest

from scenario import MODELS, author


class ScenarioTests(unittest.TestCase):
    def test_business_calls_use_only_named_or_singleton_inputs(self):
        for slug in MODELS:
            with self.subTest(slug=slug):
                case, targets = author(slug, 71, False)
                tools = {t["name"]: t for t in case["spec"]["tools"]}
                cells = {tuple(row[:3]): row[3] for row in case["book"]["cells"]}
                self.assertEqual(len(tools), 5)
                self.assertNotIn("trace_cell", tools)
                reads = [t for t in tools.values() if not t["writes"]]
                self.assertEqual(set().union(*(t["outputs"] for t in reads)), set(targets))
                self.assertEqual(len(reads), 2)
                self.assertNotIn([1, 3, 2], targets.values())  # real but undeclared summary KPI
                self.assertEqual(case["stages"][0], {"call": None, "edits": case["book"]["cells"]})
                for stage in case["stages"][1:]:
                    name, args = stage["call"]
                    schema, writes = tools[name]["inputSchema"], tools[name]["writes"]
                    self.assertFalse(schema["additionalProperties"])
                    self.assertEqual(set(args), set(schema["required"]))
                    self.assertEqual(set(args), set(writes))
                    for (arg, value), (s, r, c, raw) in zip(args.items(), stage["edits"], strict=True):
                        label = cells[s, r, c - 1]
                        self.assertNotEqual(cells[s, r, c], raw)
                        self.assertEqual(raw, str(value))
                        self.assertIn(writes[arg], (["p", s, label], ["n", label, 0, 0]))
                        self.assertLessEqual(schema["properties"][arg]["minimum"], value)
                        self.assertGreaterEqual(schema["properties"][arg]["maximum"], value)

    def test_seed_varies_mutations_without_changing_the_locked_contract(self):
        for slug in MODELS:
            a, _ = author(slug, 19, False)
            b, _ = author(slug, 20, True)
            self.assertEqual((a["book"], a["spec"]), (b["book"], b["spec"]))
            self.assertNotEqual(a["stages"][1]["edits"], b["stages"][1]["edits"])
            self.assertEqual((len(a["stages"]), len(b["stages"])), (4, 10))


if __name__ == "__main__":
    unittest.main()
