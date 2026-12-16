"""What each session step is checked against. Key side only.

edits: cells that may differ from the fixture. type "formula" = must still be a formula, "constant" = must be a constant,
"any" = either. regions: same for a rectangle, with must_contain (normalised formula text) for every cell in it.
Answers are the "RESULT:" line the step asks for.
"""

DCF_ROOT = ["ASSUMPTIONS!E6", "ASSUMPTIONS!E5"]
# Cells a correct explanation may cite: the raw-material index and inflation rows around 2028 and the cost and margin
# lines that carry it. Anything else (for example the SG&A row, which does not touch gross margin) is a wrong citation.
DCF_ALLOWED_REGIONS = [
    ("ASSUMPTIONS", "C", "G", 5, 6),
    ("MODEL", "C", "F", 4, 10),
    ("SUMMARY", "B", "B", 6, 9),
    ("RMCOST", "C", "F", 5, 400),
    ("REVENUE", "C", "F", 5, 400),
    ("UNITS", "C", "F", 5, 400),
    ("PRICE", "C", "F", 5, 400),
]

DCF_EDITS = [
    {"cell": "Assumptions!E5", "type": "formula"},
    {"cell": "Assumptions!E6", "type": "any"},
    {"cell": "Assumptions!F5", "type": "formula"},
    {"cell": "Assumptions!F6", "type": "any"},
]


def dcf_steps(fixture):
    def ev(g):
        return g["Summary"]["B3"]
    return {
        1: {"answer": {
            "root_cause_cells": {"type": "cells", "include_any": DCF_ROOT, "allowed_regions": DCF_ALLOWED_REGIONS},
            "gm_2027": {"type": "pct", "expect": lambda K: K["step1"]["Summary"]["B7"], "tol": 0.1},
            "gm_2028": {"type": "pct", "expect": lambda K: K["step1"]["Summary"]["B8"], "tol": 0.1},
        }},
        2: {"workbook": {"key": "step2", "edits": DCF_EDITS},
            "answer": {
                "enterprise_value": {"type": "num", "expect": lambda K: ev(K["step2"]), "rel": 1e-4, "abs": 1.0},
                "equity_value": {"type": "num", "expect": lambda K: K["step2"]["Summary"]["B4"], "rel": 1e-4, "abs": 1.0},
                "ev_change": {"type": "num", "expect": lambda K: ev(K["step2"]) - ev(K["step1"]), "rel": 2e-3, "abs": 1.0},
            }},
        3: {"workbook": {"key": "step3", "edits": DCF_EDITS},
            "answer": {
                "enterprise_value": {"type": "num", "expect": lambda K: ev(K["step3"]), "rel": 1e-4, "abs": 1.0},
                "ev_change_vs_8pct": {"type": "num", "expect": lambda K: ev(K["step3"]) - ev(K["step2"]), "rel": 2e-3, "abs": 1.0},
                "gm_2028": {"type": "pct", "expect": lambda K: K["step3"]["Summary"]["B8"], "tol": 0.1},
            }},
    }


SPECS = {
    "A": {"fixture": "dcf-a.xlsx", "steps": dcf_steps("dcf-a.xlsx")},
    "D": {"fixture": "dcf-d.xlsx", "steps": dcf_steps("dcf-d.xlsx")},
    "B": {"fixture": "budget.xlsx", "steps": {
        1: {"workbook": {"key": "step1", "edits": [{"cell": "Costs!H8", "type": "formula", "must_contain": ["STAFFING!H8"]}]},
            "answer": {
                "root_cell": {"type": "cell", "expect": "COSTS!H8"},
                "errors_remaining": {"type": "num_actual_errors"},
            }}}},
    "C": {"fixture": "summary-template.xlsx", "steps": {
        1: {"workbook": {"key": "step1", "edits": [],
                         "regions": [{"range": "Summary!B4:M15", "type": "formula", "must_contain": ["TRANSACTIONS!"]},
                                     {"range": "Transactions!A1:H5001", "type": "any"}],
                         "csv": {"sheet": "Transactions", "file": "transactions.csv"}},
            "answer": {
                "rows_loaded": {"type": "num", "expect": lambda K: 5000, "rel": 0, "abs": 0},
                "grand_total": {"type": "num", "expect": lambda K: K["step1"]["Summary"]["N16"], "rel": 1e-6, "abs": 0.01},
            }}}},
}
