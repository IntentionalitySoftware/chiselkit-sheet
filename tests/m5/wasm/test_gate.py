import copy
import json
import unittest

from build import CORE_FRAMES, check_frames, frames
from corpus import batch, cell
from gate import compare, snapshot, special


class GateTests(unittest.TestCase):
    def test_rejects_one_ulp(self):
        req = {"batches": [batch([cell(1, 1, "=0.1+0.2")])]}
        response = {"sheets": [[1, "Sheet1"]], "diffs": [{"Ok": {"tx_id": 1}}],
                    "cells": [{"sheet_id": 1, "row": 1, "col": 1,
                               "value": ["number", "3fd3333333333334"]}]}
        reference = snapshot(copy.deepcopy(response), req)
        compare("unit", req, json.dumps(response), reference)
        response["cells"][0]["value"][1] = "3fd3333333333333"
        with self.assertRaisesRegex(AssertionError, "wasm mismatch"):
            compare("unit", req, json.dumps(response), reference)

    def test_unequal_missing_and_ambiguous_frames(self):
        full = dict.fromkeys(CORE_FRAMES, 432) | {"evaluate_function": 2640}
        lower = dict.fromkeys(CORE_FRAMES, 432) | {"tier_dispatch": 560}
        rows = {"tier3_full": full, "tier1_table": lower}
        check_frames(rows)
        lower["evaluate_node_or_union"] += 16
        with self.assertRaisesRegex(AssertionError, "evaluate_node_or_union"):
            check_frames(rows)
        with self.assertRaisesRegex(AssertionError, "missing recursive frames"):
            frames("(module)")
        head = "\n (func $_RNvM13ironcalc_base5Model13evaluate_cell (param i32)"
        with self.assertRaisesRegex(AssertionError, "ambiguous frame"):
            frames(head + "\n )" + head + "\n )")

    def test_in_loop_fallback_cannot_mask_cycle(self):
        for name, _, req in special(105):
            if name not in {"masked-dynamic", "masked-static"}:
                continue
            response = {"sheets": [[1, "Sheet1"]], "diffs": [{"Ok": {"tx_id": 1}}],
                        "cells": [{"sheet_id": 1, "row": 1, "col": c, "value": v}
                                  for c, v in ((1, ["error", "#CIRC!"]),
                                               (2, ["number", "4045000000000000"]))]}
            compare(name, req, json.dumps(response), None)
            response["cells"][0]["value"] = ["number", "401c000000000000"]
            with self.assertRaisesRegex(AssertionError, name):
                compare(name, req, json.dumps(response), None)


if __name__ == "__main__":
    unittest.main()
