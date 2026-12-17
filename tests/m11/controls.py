"""M11 oracle-side controls (docs/contracts/m11.md §12), run before any candidate code: the change
checker, the viewer, the register cut and normalization, General's rule and the M10 contract check
with M11's additions must each catch a synthetic bad answer; the generator is deterministic."""

import copy
import json
import sys
from pathlib import Path

from formats import general_problem
from harness import EMPTY, Failures, Grid, check_change, normalize_ref_errors, replay, same_up_to_ulps
from mirror import Generator, Mirror, compare, display_comparable, entry, normalized_candidate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m10"))
import contract as m10_contract  # noqa: E402

N1, N2 = ["number", "3ff0000000000000"], ["number", "4000000000000000"]


def st(value, formula=None, fmt="General", display="", spill=None):
    return (value, formula, fmt, display, spill)


def cell(key, state):
    s, r, c = key
    v, f, fmt, d, sp = state
    return {"sheet_id": s, "row": r, "col": c, "value": v, "formula": f, "format": fmt, "display": d,
            "spill": None if sp is None else {"rows": sp[0], "cols": sp[1]}}


def change_controls(failures):
    tabs = [[1, "Sheet1"], [2, "Data"]]
    before = Grid(tabs, [], {(1, 1, 1): st(N1, display="1"), (1, 3, 1): st(N2, display="2"),
                             (1, 4, 2): st(N2, "=A4", display="2"), (2, 1, 1): st(N1, display="1")})
    # insertRows 2:2 on Sheet1: A3 moves to A4; B4 (=A4) moves to B5 and becomes =A5; a new A2.
    after = Grid(tabs, [], {(1, 1, 1): st(N1, display="1"), (1, 2, 1): st(N1, display="1"),
                            (1, 4, 1): st(N2, display="2"), (1, 5, 2): st(N2, "=A5", display="2"),
                            (2, 1, 1): st(N1, display="1")})
    good = {"tx": "5", "structure": [{"op": "insertRows", "sheet_id": 1, "at": 2, "count": 1}],
            "cells": [cell((1, 2, 1), after.cells[(1, 2, 1)]), cell((1, 5, 2), after.cells[(1, 5, 2)])]}
    failures.expect("control: the good change set passes", check_change(before, good, after, "5"), [])
    failures.check("control: the viewer replays it", replay(before, good) == after)
    mutants = {
        "a dropped cell": lambda c: c["cells"].pop(0),
        "an unchanged cell listed": lambda c: c["cells"].insert(0, cell((1, 1, 1), before.cells[(1, 1, 1)])),
        "a wrong shift": lambda c: c["structure"][0].__setitem__("at", 4),
        "a missing shift": lambda c: c["structure"].clear(),
        "a stale display": lambda c: c["cells"][1].__setitem__("display", "1"),
        "unsorted cells": lambda c: c["cells"].reverse(),
        "a wrong tx": lambda c: c.__setitem__("tx", "4"),
        "tabs sent although unchanged": lambda c: c.__setitem__("sheets", tabs),
        "a spurious truncation": lambda c: (c.__setitem__("truncated", True), c.__setitem__("cells", None)),
        "a structural op with an extra key": lambda c: c["structure"][0].__setitem__("extra", 1),
    }
    for label, mutate in mutants.items():
        bad = copy.deepcopy(good)
        mutate(bad)
        failures.check(f"control: the change checker catches {label}", check_change(before, bad, after, "5"))
    renamed = Grid([[1, "Sheet1"], [2, "Renamed"]], [], after.cells)
    failures.check("control: missing tabs after a rename are caught", check_change(after, {
        "tx": "6", "structure": [], "cells": []}, renamed, "6"))
    named = Grid(tabs, [{"name": "Rate", "scope": None, "definition": "Sheet1!$A$1"}], after.cells)
    failures.check("control: missing names are caught", check_change(after, {"tx": "6", "structure": [], "cells": []},
                                                                    named, "6"))
    dropped = Grid([[1, "Sheet1"]], [], {k: v for k, v in after.cells.items() if k[0] == 1})
    ok = {"tx": "7", "structure": [{"op": "deleteSheet", "sheet_id": 2}], "sheets": [[1, "Sheet1"]], "cells": []}
    failures.expect("control: a deleted tab needs no cell entries", check_change(after, ok, dropped, "7"), [])
    failures.check("control: a deleted tab without its op is caught",
                   check_change(after, {**ok, "structure": []}, dropped, "7"))


def cut_controls(failures):
    failures.expect("control: qualified #REF! forms normalize",
                    [normalize_ref_errors(t, ["Data"]) for t in
                     ("=Data!#REF!", "=#REF!A5", "=SUM(#REF!A1:A9)", "='My Tab'!#REF!+1", "=Data!A5", "='Data'!B2:C3", "=Other!A1")],
                    ["=#REF!", "=#REF!", "=SUM(#REF!)", "=#REF!+1", "=#REF!", "=#REF!", "=Other!A1"])
    quoted_ref_grid = Grid(
        [[2, "Plan 2"], [1, "Sheet1"]],
        [{"name": "nm_base4", "scope": 2, "definition": "'Plan 2'!#REF!"},
         {"name": "nm_rate1", "scope": None, "definition": "'Plan 2'!$A$2:$A$5"},
         {"name": "nm_gone_tab", "scope": None, "definition": "'Old Tab'!$B$3"}],
        {},
    )
    failures.expect("control: quoted tab #REF! in name definitions normalizes before unquoting",
                    normalized_candidate(quoted_ref_grid, ["Old Tab"]).names,
                    [{"name": "nm_base4", "scope": 2, "definition": "#REF!"},
                     {"name": "nm_gone_tab", "scope": None, "definition": "#REF!"},
                     {"name": "nm_rate1", "scope": None, "definition": "Plan 2!$A$2:$A$5"}])
    unquoted_bad = Grid([[2, "Plan 2"]], [{"name": "nm_bad", "scope": 2, "definition": "Plan 2!#REF!"}], {})
    failures.check("control: invalid unquoted tab name with space is not collapsed",
                   normalized_candidate(unquoted_bad, []).names[0]["definition"] != "#REF!")
    mirror = Mirror()
    try:
        for op in ({"kind": "defineName", "name": "Rate", "scope": None, "definition": "=Sheet1!$B$2"},
                   {"kind": "input", "sheet": "Sheet1", "row": 2, "col": 2, "input": "7"},
                   {"kind": "input", "sheet": "Sheet1", "row": 1, "col": 4, "input": "=Rate*2"},
                   {"kind": "insertRows", "sheet": "Sheet1", "at": 1, "count": 1}):
            assert mirror.apply(op) is None
        expected = mirror.expected()
        failures.expect("control: the cut moves the name", expected.names,
                        [{"name": "Rate", "scope": None, "definition": "Sheet1!$B$3"}])
        failures.expect("control: and the oracle reads through it", expected.cells[(1, 2, 4)][0], ["number", "402c000000000000"])
        uncut = Grid(expected.sheets, [{"name": "Rate", "scope": None, "definition": "Sheet1!$B$2"}],
                     {**expected.cells, (1, 2, 4): (["number", "0000000000000000"],) + expected.cells[(1, 2, 4)][1:]})
        failures.check("control: pristine's uncut answer fails the comparison", compare(uncut, expected, []))
        failures.expect("control: the cut answer passes", compare(expected, expected, []), [])
    finally:
        mirror.close()
    first, second = Mirror(), Mirror()
    try:
        a = [[entry(op) for op in Generator(11, first).batch()] for _ in range(15)]
        b = [[entry(op) for op in Generator(11, second).batch()] for _ in range(15)]
        failures.check("control: the generator is deterministic", json.dumps(a) == json.dumps(b))
    finally:
        first.close()
        second.close()


def display_controls(failures):
    for x, shown in ((1234.56789012, "1234.56789012"), (3141592653.589793, "3141592653.589793205"),
                     (1 / 3, "0.33"), (123456789012, "123456789012"), (1234.5, "1234.50")):
        failures.check(f"control: General rejects {shown!r} for {x!r}", general_problem(x, shown))
    for x, shown in ((1234.56789012, "1234.56789"), (1 / 3, "0.333333333"), (123456789012, "1.23457E+11"), (0.5, "0.5")):
        failures.expect(f"control: General accepts {shown!r}", general_problem(x, shown), None)
    failures.check("control: a rounding tie is left to the Excel table",
                   not display_comparable((["number", "3fc0000000000000"], None, "0.00", "0.12", None)))
    failures.check("control: a non-tie is compared",
                   display_comparable((["number", "3fc999999999999a"], None, "0.00", "0.20", None)))


def m10_contract_controls(failures):
    from harness import M11_LIMITS, M11_METHODS
    base = {"methods": {m: {"write": m in m10_contract.WRITES or m == "revertTo", "input": {"type": "object"},
                            "output": {"type": "object", "additionalProperties": False}, "errors": []}
                        for m in M11_METHODS}, "limits": dict(M11_LIMITS)}

    def method_problems(spec):
        return [p for p in m10_contract.json_problems(spec, None)
                if p.startswith("methods are") or ".write is" in p or p.startswith("limits are")]

    failures.expect("control: M10's contract check accepts M11's additions", method_problems(base), [])
    for label, mutate in (("an unlisted method", lambda s: s["methods"].__setitem__("sortRange", s["methods"]["head"])),
                          ("an unlisted limit", lambda s: s["limits"].__setitem__("maxRows", 5)),
                          ("a changed M10 limit", lambda s: s["limits"].__setitem__("maxEdits", 501)),
                          ("a missing M10 method", lambda s: s["methods"].pop("lastEdited")),
                          ("a changed M11 limit", lambda s: s["limits"].__setitem__("maxChangeCells", 1))):
        bad = copy.deepcopy(base)
        mutate(bad)
        failures.check(f"control: M10's contract check refuses {label}", method_problems(bad))


def ulp_controls(failures):
    proof = {"nodes": [{"cell": [1, 1, 1], "value": ["number", "4152c5941291a639"], "formula": "=A2"}]}
    near = copy.deepcopy(proof)
    near["nodes"][0]["value"][1] = "4152c5941291a63a"
    failures.check("control: a 1-ulp drift in a proof value is tolerated", same_up_to_ulps(near, proof))
    for label, mutate in (("a far value", lambda p: p["nodes"][0]["value"].__setitem__(1, "4152c5941292a639")),
                          ("a sign flip", lambda p: p["nodes"][0]["value"].__setitem__(1, "c152c5941291a639")),
                          ("another formula", lambda p: p["nodes"][0].__setitem__("formula", "=A3")),
                          ("another kind", lambda p: p["nodes"][0].__setitem__("value", ["text", "4152c5941291a639"])),
                          ("a missing node", lambda p: p["nodes"].pop())):
        bad = copy.deepcopy(proof)
        mutate(bad)
        failures.check(f"control: the proof comparison catches {label}", not same_up_to_ulps(bad, proof))
    failures.check("control: a Grid never equals a failure string", Grid([], [], {}) != "read failed")


def main():
    failures = Failures()
    ulp_controls(failures)
    change_controls(failures)
    cut_controls(failures)
    display_controls(failures)
    m10_contract_controls(failures)
    return failures.report("controls")


if __name__ == "__main__":
    sys.exit(main())
