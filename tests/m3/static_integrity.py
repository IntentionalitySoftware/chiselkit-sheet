"""Hand-drawn static findings; stock IronCalc separately witnesses parse status and values."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from gate import build, check, run, wire
from integrity import CYCLE, ORPHAN, _flag, _ordered, _step
from lineage import coordinates


def addr(a1):
    return (1, *coordinates(a1))


def cycle(*cells):
    return _flag(CYCLE, *map(addr, cells))


def orphan(*cells):
    return _flag(ORPHAN, *map(addr, cells))


def state(writes, *flags, invalid=()):
    return writes, _ordered(flags), list(map(addr, invalid))


def cases():
    yield "dormant-self", (), [
        state({"A1": "1", "Z1": "=IF(A1,17,Z1)"}, cycle("Z1")),
        state({"A1": "0"}, cycle("Z1")),
        state({"Z1": "=17"}),
    ]
    yield "dormant-sum-and-row-veto", (), [
        state({"A2": "3", "B2": "5", "D1": "=IF(TRUE,7,SUM(A1:B1))",
               "F1": "=CHOOSE(1,0,B2)"}),
        state({"F1": "=0"}, orphan("A2", "B2")),
        state({"F1": "=IF(FALSE,SUM(B2:C2),0)"}),
    ]
    yield "mixed-reference-and-scalar-arm", (), [
        state({"A3": "2", "D1": "=SUM(IF(TRUE,4,A1:A2))"}, orphan("A3")),
        state({"D1": "=SUM(IF(FALSE,4,A1:A2))"}, orphan("A3")),
    ]
    yield "only-reader-in-untaken-branch", (), [
        state({"A3": "7", "B3": "2", "D1": "=SUM(A1:B2)",
               "G1": "=IF(FALSE,MAX(B3:C5),17)"}),
        state({"G1": "=IF(FALSE,MAX(C3:D5),17)"}, orphan("A3", "B3")),
    ]
    yield "range-interior-and-feeder", (), [
        state({"A1": "=IF(FALSE,SUM(C2:E4),9)", "D3": "=A1", "C5": "=A1"},
              cycle("A1", "D3")),
        state({"A1": "=IF(FALSE,SUM(C2:C4),9)"}),
    ]
    yield "whole-column-and-row", (), [
        state({"C19": "=IF(TRUE,2,SUM(C:C))", "Z87": "=IF(TRUE,3,SUM(87:87))"},
              cycle("C19"), cycle("Z87")),
        state({"C19": "=IF(TRUE,2,SUM(D:D))", "Z87": "=IF(TRUE,3,SUM(88:88))"}),
    ]
    yield "nested-defined-name-and-unused-name", (
        ("FirstLink", "Sheet1!$C$1"), ("SecondLink", "FirstLink"),
        ("UnusedLink", "Sheet1!$A$2"),
    ), [
        state({"A1": "=IF(TRUE,1,SecondLink)", "C1": "=A1", "A2": "7", "E1": "=SUM(A1)"},
              cycle("A1", "C1"), orphan("A2")),
        state({"A1": "=1"}, orphan("A2")),
    ]
    yield "dynamic-target-vs-textual-base", (), [
        state({"A1": "=INDIRECT(D1)", "D1": "C1", "C1": "=A1", "B2": "7",
               "E1": "=SUM(B1)", "F1": '=INDIRECT("B2")'}, orphan("B2")),
        state({"D1": "F1"}, orphan("B2")),
        state({"A1": "=IF(TRUE,9,OFFSET(C1,0,1))"}, cycle("A1", "C1"), orphan("B2")),
        state({"A1": "=OFFSET(A1,0,1)"}, cycle("A1"), orphan("B2")),
    ]
    yield "lambda-and-let-scope", (("shadow", "Sheet1!$Z$1"),), [
        state({"Z1": "=LAMBDA(x,IF(TRUE,17,Z1+x))"}, cycle("Z1")),
        state({"Z1": "=LAMBDA(x,x+1)"}),
        state({"Z1": "=LAMBDA(shadow,shadow+1)"}, invalid=("Z1",)),
        state({"Z1": "=LET(unused,Z1,17)"}, cycle("Z1")),
        state({"Z1": "=LET(shadow,17,shadow)"}),
    ]
    yield "named-function-body", (("Callable", "LAMBDA(x,Sheet1!$Z$1+x)"),), [
        state({"Z1": "=IF(TRUE,17,Callable(1))"}, cycle("Z1")),
        state({"Z1": "=17"}),
    ]
    yield "spill-anchor-not-footprint", (), [
        state({"A1": "=SEQUENCE(1,IF(TRUE,2,C1))", "C1": "=B1"}),
        state({"C1": "=IF(TRUE,3,A1#)"}, cycle("A1", "C1")),
        state({"A1": "=SEQUENCE(1,IF(TRUE,1,C1))"}, cycle("A1", "C1")),
    ]
    yield "explicit-vs-implicit-intersection", (), [
        state({"A1": "=IF(TRUE,2,SUM(A1:A3 A2:B3))"}),
        state({"A1": "=IF(TRUE,2,SUM(A1:B3 A1:A2))"}, cycle("A1")),
        state({"A1": "=IF(TRUE,2,@A1:A3)"}, cycle("A1")),
    ]
    yield "metadata-and-parse-errors", (), [
        state({"A1": "=ROW(A1)", "C1": "=SUM($C$1:OFFSET(C1,1,1))", "D1": "=C1"}, cycle("A1"),
              invalid=("C1",)),
        state({"A1": '="A1"', "C1": "=#REF!+C1"}, cycle("C1")),
        state({"C1": "=IF(TRUE,17,MissingTable[C1])"}, invalid=("C1",)),
    ]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", choices=("debug", "release"), required=True)
    args = p.parse_args()
    oracle = build(args.profile, "oracle")
    jobs = []
    for name, names, states in cases():
        targets = sorted({addr(a) for writes, _, _ in states for a in writes})
        scenario = {"sheets": [[1, "Sheet1"]], "names": names, "steps": [
            _step([(*addr(a), raw) for a, raw in writes.items()], targets)
            for writes, _, _ in states]}
        expected = []
        for tx, ((_, flags, invalid), snapshot) in enumerate(
                zip(states, run(oracle, scenario), strict=True), 1):
            actual = set(map(tuple, snapshot["parse_errors"]))
            check(actual == set(invalid), f"{name} tx{tx}: parse errors {actual} != {invalid}")
            values = {tuple(c[:3]): c[4] for c in snapshot["cells"]}
            expected.append((wire(flags), [values.get(a, ["blank"]) for a in targets]))
        jobs.append((name, scenario, expected))

    candidate = build(args.profile, "candidate")
    errors = []
    with TemporaryDirectory() as tmp:
        for name, scenario, expected in jobs:
            db = Path(tmp, name + ".sqlite")
            replay = {**scenario, "steps": [{**s, "cells": []} for s in scenario["steps"]]}
            for mode, source in (("record", scenario), ("replay", replay)):
                rows = run(candidate, source, mode, db, "v" * len(expected))
                for tx, (row, (flags, values)) in enumerate(zip(rows, expected, strict=True), 1):
                    label = f"{name} {mode} tx{tx}"
                    if row["flags"] != flags:
                        errors.append(f"{label}: got {row['flags']}; want {flags}")
                    if row["values"] != values:
                        errors.append(f"{label}: values differ from pristine IronCalc")
    print(f"Static integrity {args.profile}: {len(jobs)} histories, "
          f"{2 * sum(len(e) for _, _, e in jobs)} live/replay checkpoints")
    check(not errors, "\n".join(errors))


if __name__ == "__main__":
    main()
