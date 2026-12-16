"""What each session step is checked against. Key side only.

Two kinds of workbook step:
  strict   edits: cells that may differ from the fixture, everything else must be unchanged. type "formula" = must still be a
           formula, "constant" = must be a constant, "any" = either. regions: same for a rectangle, with must_contain
           (normalised formula text) for every cell in it. Used where the prompt says "do not change any other cell" (B, C).
  outcome  (mode "outcome", the DCF steps 2 and 3) the prompt states results, not a route: every original formula must still be
           a formula that refers to something (not a typed-in number), every key value must match, no error cells. Cells in
           "exempt" are the mechanism cells whose own value depends on the route taken (here the raw-material index and
           inflation rows) and are not compared; everything downstream of them is.
Answers are the "RESULT:" line the step asks for.
"""

DCF_ROOT = ["ASSUMPTIONS!E6", "ASSUMPTIONS!E5"]
# Cells that cannot explain a gross-margin move because gross margin does not depend on them: the SG&A, R&D, D&A, capex and
# working-capital rows, the valuation inputs, the valuation tab, and the model lines below gross profit. Citing one of them is
# a wrong citation. Every other cell is neutral: a correct explanation may walk through units, prices, labor or freight too.
DCF_FORBIDDEN_REGIONS = [
    ("ASSUMPTIONS", "C", "J", 13, 24),
    ("VALUATION", "A", "J", 1, 20),
    ("MODEL", "C", "J", 11, 23),
    ("SUMMARY", "B", "B", 3, 5),
    ("SUMMARY", "B", "B", 10, 12),
]
DCF_EXEMPT = ["Assumptions!E5:J6"]


def dcf_steps(fixture):
    def ev(g):
        return g["Summary"]["B3"]
    return {
        1: {"answer": {
            "root_cause_cells": {"type": "cells", "include_any": DCF_ROOT, "forbidden_regions": DCF_FORBIDDEN_REGIONS},
            "gm_2027": {"type": "pct", "expect": lambda K: K["step1"]["Summary"]["B7"], "tol": 0.1},
            "gm_2028": {"type": "pct", "expect": lambda K: K["step1"]["Summary"]["B8"], "tol": 0.1},
        }},
        2: {"workbook": {"key": "step2", "mode": "outcome", "exempt": DCF_EXEMPT},
            "answer": {
                "enterprise_value": {"type": "num", "expect": lambda K: ev(K["step2"]), "rel": 1e-4, "abs": 1.0},
                "equity_value": {"type": "num", "expect": lambda K: K["step2"]["Summary"]["B4"], "rel": 1e-4, "abs": 1.0},
                "ev_change": {"type": "num", "expect": lambda K: ev(K["step2"]) - ev(K["step1"]), "rel": 2e-3, "abs": 1.0},
            }},
        3: {"workbook": {"key": "step3", "mode": "outcome", "exempt": DCF_EXEMPT},
            "answer": {
                "enterprise_value": {"type": "num", "expect": lambda K: ev(K["step3"]), "rel": 1e-4, "abs": 1.0},
                "ev_change_vs_8pct": {"type": "num", "expect": lambda K: ev(K["step3"]) - ev(K["step2"]), "rel": 2e-3, "abs": 1.0},
                "gm_2028": {"type": "pct", "expect": lambda K: K["step3"]["Summary"]["B8"], "tol": 0.1},
            }},
    }


def f_steps():
    """Session F: 20 cumulative what-ifs (answers only, the state lives in the agent's own tools), then history questions. Only step 25
    saves a workbook (restored.xlsx), checked as an outcome: every key value of the state after step RESTORE, no formula replaced."""
    import fspec
    steps = {}

    def valuation(getter):
        return {
            "enterprise_value": {"type": "num", "expect": lambda K, g=getter: g(K)["ev"], "rel": 1e-4, "abs": 1.0},
            "equity_value": {"type": "num", "expect": lambda K, g=getter: g(K)["eq"], "rel": 1e-4, "abs": 1.0},
            "equity_per_share": {"type": "num", "expect": lambda K, g=getter: g(K)["eps"], "rel": 1e-4, "abs": 0.005},
        }

    for i in range(1, fspec.N_WHATIF + 1):
        steps[i] = {"answer": valuation(lambda K, i=i: K["evs"][str(i)])}
    n = fspec.N_WHATIF
    steps[n + 1] = {"answer": valuation(lambda K: K["evs"][str(fspec.BACK_TO)])}
    steps[n + 2] = {"answer": {"changed_inputs": {"type": "num", "expect": lambda K: len(K["changed"]), "rel": 0, "abs": 0},
                               "changed_list": lambda K: K["changed"]}}
    steps[n + 3] = {"answer": {
        "step": {"type": "num", "expect": lambda K: K["most"]["step"], "rel": 0, "abs": 0},
        "ev_change": {"type": "num", "expect": lambda K: K["most"]["change"], "rel": 1e-3, "abs": 1.0}}}
    steps[n + 4] = {"answer": valuation(lambda K: K["without"])}
    steps[n + 5] = {"workbook": {"key": "restored", "mode": "outcome", "exempt": []},
                    "answer": valuation(lambda K: K["evs"][str(fspec.RESTORE)])}
    return steps


def g_steps():
    """Session G: find (answer), edit (outcome-checked workbook), follow-up (outcome-checked workbook)."""
    rates_other = [("RATES", "C", "C", r, r) for r in (5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16)]
    forbidden = rates_other + [("RATES", "E", "G", 4, 12), ("LANES", "A", "F", 4, 700)]
    return {
        1: {"answer": {
            "root_cause_cells": {"type": "cells", "include_any": ["RATES!C13"], "forbidden_regions": forbidden},
            "aug_cost_per_tonne": {"type": "num", "expect": lambda K: K["step1"]["Summary"]["E12"], "rel": 1e-4, "abs": 0.01},
            "sept_cost_per_tonne": {"type": "num", "expect": lambda K: K["step1"]["Summary"]["E13"], "rel": 1e-4, "abs": 0.01},
            "top_lanes": {"type": "ordered_ids", "expect": lambda K: K["lanes"]["top3"]},
        }},
        2: {"workbook": {"key": "step2", "mode": "outcome", "exempt": []},
            "answer": {
                "fy_cost": {"type": "num", "expect": lambda K: K["step2"]["Summary"]["D17"], "rel": 1e-4, "abs": 1.0},
                "sept_cost_per_tonne": {"type": "num", "expect": lambda K: K["step2"]["Summary"]["E13"], "rel": 1e-4, "abs": 0.01},
                "fy_cost_change": {"type": "num", "expect": lambda K: K["step2"]["Summary"]["D17"] - K["step1"]["Summary"]["D17"],
                                   "rel": 1e-3, "abs": 1.0},
            }},
        3: {"workbook": {"key": "step3", "mode": "outcome", "exempt": []},
            "answer": {
                "fy_cost": {"type": "num", "expect": lambda K: K["step3"]["Summary"]["D17"], "rel": 1e-4, "abs": 1.0},
                "sept_cost_per_tonne": {"type": "num", "expect": lambda K: K["step3"]["Summary"]["E13"], "rel": 1e-4, "abs": 0.01},
                "fy_cost_change_vs_25pct": {"type": "num", "expect": lambda K: K["step3"]["Summary"]["D17"] - K["step2"]["Summary"]["D17"],
                                            "rel": 1e-3, "abs": 1.0},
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
    "F": {"fixture": "dcf-d.xlsx", "steps": f_steps()},
    "G": {"fixture": "network.xlsx", "steps": g_steps()},
}
