from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest

from tiers import compare, scenario, schema_admission


spec = importlib.util.spec_from_file_location(
    "evaluator_lock", Path(__file__).resolve().parents[2] / "scripts/check-m2-evaluator.py")
lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lock)


class RefereeControls(unittest.TestCase):
    def test_named_finance_requires_tier_two_not_full(self):
        value = {"sheet_id": 1, "row": 2, "col": 1, "value": ["number", "4020000000000000"]}
        oracle = lambda q: {"sheets": [[1, "Sheet1"]], "cells": [value]}
        wrong = lambda q: {"schema_error": "CapabilityNotInstalled { required_tier: tier3_full }"}
        with self.assertRaisesRegex(AssertionError, "tier3_full"):
            schema_admission(oracle, [wrong], [])

    def test_evaluator_lock_is_positional(self):
        path = Path("functions/mod.rs")
        src = (lock.UPSTREAM / path).read_bytes()
        good = src.replace(lock.DISPATCH_POINT, lock.TIER_DISPATCH + lock.DISPATCH_POINT)
        self.assertTrue(lock.allowed(path, src, good))
        self.assertFalse(lock.allowed(path, src, lock.TIER_DISPATCH + src))
        self.assertFalse(lock.allowed(path, src, good.replace(b"self.fn_sum(args, cell)", b"self.fn_min(args, cell)")))
        self.assertFalse(lock.allowed(Path("evaluation.rs"), b"original", b"hook"))

    def test_refinement_fails_on_one_bit_or_a_changed_diff(self):
        q = scenario("SUM", -80, 30, 0, 4)
        data = dict(sheets=[[1, "Sheet1"], [37, "Side"]], cells=[
            dict(sheet_id=1, row=9, col=5, value=["number", "4059000000000000"])])
        full = {**data, "diffs":[{"Ok":{"tx_id":i+1}} for i in range(3)]}
        peers = [lambda q: full]*4
        compare(q, "SUM", 0, 0, lambda q: data, peers, True)
        for field in ("value", "diff"):
            bad = deepcopy(full)
            if field == "diff":
                bad["diffs"][1]["Ok"]["tx_id"] += 1
            else:
                bad["cells"][0]["value"][1] = "4059000000000001"
            with self.assertRaises(AssertionError):
                compare(q, "SUM", 0, 0, lambda q: data, [lambda q: bad, *peers[1:]], True)

    def test_two_identical_candidates_are_not_a_referee(self):
        q = scenario("ABS", 2, 3, 0, 1)
        data = dict(sheets=[[1, "Sheet1"], [37, "Side"]], cells=[{"value":["text","known"]}])
        wrong = {**data, "cells":[{"value":["text","wrong"]}], "diffs":[{"Ok":{}}]*3}
        with self.assertRaises(AssertionError):
            compare(q, "ABS", 1, 1, lambda q: data, [lambda q: wrong]*4, True)
