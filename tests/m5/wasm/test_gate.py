import copy
import json
import re
import unittest

from build import (CORE_FRAMES, OPT_LEVEL, ROOT, check_frames, check_ungated, frame_controls, frames,
                   recursion_guard)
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
        full = dict.fromkeys(CORE_FRAMES, 432) | {"evaluate_function": 448, "evaluate_function_path": 2016}
        lower = dict.fromkeys(CORE_FRAMES, 432) | {"tier_dispatch": 256, "tier_dispatch_path": 1488}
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

    def test_frameless_dispatch(self):
        def func(name, frame, *calls):
            body = "".join(f"\n  (call ${c})" for c in calls)
            if frame:
                body = ("\n  (global.set $__stack_pointer\n   (i32.sub\n    (global.get $__stack_pointer)"
                        f"\n    (i32.const {frame})\n   )\n  )") + body
            return f"\n (func ${name} (param i32){body}\n )"

        def model(symbol):
            return f"_RNvMs_NtCs0_13ironcalc_base5model5Model{len(symbol)}{symbol}"

        cell, ctx, union = (model(s) for s in ("evaluate_cell", "evaluate_node_in_context", "evaluate_node_or_union"))
        wat = (func(cell, 112, union) + func(ctx, 48, cell) + func(union, 608, model("evaluate_function"))
               + func(model("evaluate_function"), 0, model("fn_sum"), "_RNvCs0_4libm3exp")
               + func(model("fn_sum"), 304, ctx) + func("_RNvCs0_4libm3exp", 4096))
        full = frames(wat)
        self.assertEqual(full, {"evaluate_node_or_union": 608, "evaluate_node_in_context": 48, "evaluate_cell": 112,
                                "evaluate_function": 0, "evaluate_function_path": 304})
        with self.assertRaisesRegex(AssertionError, "nonstandard shadow-stack use"):
            frames(wat.replace("(call $_RNvCs0_4libm3exp)", "(global.set $__stack_pointer (i32.const 8))"))
        with self.assertRaisesRegex(AssertionError, "missing shadow-stack prologue for Model::evaluate_cell"):
            frames(wat.replace(func(cell, 112, union), func(cell, 0, union)))
        with self.assertRaisesRegex(AssertionError, "never re-enters the recursion"):
            frames(wat.replace(func(model("fn_sum"), 304, ctx), func(model("fn_sum"), 304)))
        lower = dict(full)
        del lower["evaluate_function"], lower["evaluate_function_path"]
        lower |= {"tier_dispatch": 320, "tier_dispatch_path": 624}
        rows = {"tier3_full": full, "tier0_calc": lower}
        check_frames(rows)
        frame_controls(rows)
        check_ungated(full, dict(full))
        for key in full:
            with self.assertRaisesRegex(AssertionError, "independently ungated"):
                check_ungated(full, {**full, key: full[key] + 16})
        with self.assertRaisesRegex(AssertionError, "independently ungated"):
            check_ungated(full, {**full, "evaluate_function": 16})
        with self.assertRaisesRegex(AssertionError, "dispatch path 640 B > full 304 B"):
            check_frames({**rows, "tier0_calc": {**lower, "tier_dispatch_path": 640}})
        depth, stack = recursion_guard()
        self.assertEqual((depth, stack), (64, 256 * 1024))
        with self.assertRaisesRegex(AssertionError, "recursion guard"):
            check_frames(rows, guard=(depth, depth * (768 + 624) - 1))

    def test_opt_level_is_production(self):
        build = (ROOT / "sheets/worker/build.mjs").read_text()
        self.assertEqual(re.findall(r'CARGO_PROFILE_RELEASE_OPT_LEVEL: "([^"]*)"', build), [OPT_LEVEL])
        self.assertIn('run("wasm-opt", ["-g", "-Oz", ...features, built,', build)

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
