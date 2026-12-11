import unittest

from claims import Claim, Qualified, exact_difference
from gate import wire
from integrity import CYCLE
from lineage import Referee
from redteam_lineage import flag, tag
from round2_selectors import differences


class ClaimTests(unittest.TestCase):
    def setUp(self):
        a, b = self.a, self.b = (1, 1, 1), (1, 1, 2)
        formula = "=IF(RAND()<2,B1,A1)"
        ref = Referee({"sheets": [[1, "Sheet1"]], "names": []}, {"cells": [
            [*a, formula, tag(7), True], [*b, "7", tag(7), False]]})
        self.control = Claim(a, None, Qualified(ref, {b: 1}, a, set(), set(), {a, b}))
        self.nodes = [
            dict(cell=list(a), formula=formula, value=tag(7), last_tx=None,
                 reads=[], possible_reads=[list(a), list(b)], certainty="conservative"),
            dict(cell=list(b), formula=None, value=tag(7), last_tx=1,
                 reads=[], possible_reads=[], certainty="exact")]
        self.response = {"declined": "uncertain selector", "possible": {"target": list(a), "nodes": self.nodes}}

    def test_exact_and_declined_are_not_interchangeable(self):
        self.assertIsNone(self.control.difference(self.response))
        self.assertIsNotNone(self.control.difference("exact bytes"))
        self.assertIsNotNone(exact_difference(self.response, "exact bytes"))
        self.assertIsNotNone(self.control.difference({"declined": "uncertain", "possible_error": "unknown"}))

    def test_possible_label_does_not_excuse_omitted_or_misclassified_reads(self):
        self.nodes[0]["possible_reads"].pop()
        self.assertIn("omits required read", self.control.difference(self.response))
        self.nodes[0]["reads"] = [list(self.b)]
        self.assertIn("confirmed reads", self.control.difference(self.response))

    def test_union_must_be_materialized(self):
        self.nodes.pop()
        self.assertIn("closure omits", self.control.difference(self.response))

    def test_declined_trace_cannot_change_static_cycle(self):
        cycle = flag(CYCLE, self.a)
        exact = wire([cycle])
        possible = wire([{**cycle, "certainty": "possible"}])
        expected = [([self.control], exact)]
        for got in (exact, "[]", possible):
            row = {"proofs": [self.response], "flags": got}
            self.assertEqual(bool(list(differences([row], expected))), got != exact)
