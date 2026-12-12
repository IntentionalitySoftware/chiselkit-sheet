"""Compare semantic changes, including unauthored spill children, against upstream."""

import argparse
import subprocess

from gate import build, built_executable, session
from red_detection import counter
from referee import catalogue, check, compact_diff, parse, wire


def main(executable, oracle_only=False):
    book = {
        "sheets": [[1, "Sheet1"], [88, "Dispatch"], [7, "Summary"]],
        "names": [["Units", "Dispatch!$A$1"]],
        "cells": [
            [88, 1, 1, "3"], [88, 3, 3, "=SEQUENCE(Units)"],
            [7, 1, 1, "Expected"], [7, 1, 2, "=Units*0.1"],
            [7, 2, 1, "State"], [7, 2, 2, '=IF(Units=2,"Réserve",Units)'],
            [1, 12, 8, '=IF(Units=2,"é",1/0)'],
        ],
    }
    batches = [[[88, 1, 1, x]] for x in ("2", "4", "3")]
    history = wire({**book, "batches": batches})
    output = subprocess.check_output([executable("oracle")], input=history, text=True)
    snaps = [parse(line) for line in output.splitlines()]
    check(len(snaps) == 4, "missing upstream snapshot")
    expected = {
        "s": book["sheets"], "n": book["names"], "p": [["Units", 88, 1, 1]],
        "k": [["Expected", 7, 1, 2], ["State", 7, 2, 2]], "t": [], "f": [],
    }
    for i, snap in enumerate(snaps[1:]):
        diff = compact_diff(i+2, snap["moved"], expected)
        check(diff["other"][0] == (2, 3, 1)[i], "missing upstream spill or typed change")
        check(isinstance(diff["k"][1], str) == (i == 2), "wrong upstream endpoint types")
    if oracle_only:
        print("M4 upstream spill growth/shrink and tagged endpoints: OK")
        return
    with session(counter()) as count, session(executable("candidate")) as ask:
        check(ask(book) == {"state": snaps[0]["state"]}, "initial state")
        text = ask({"describe": 1500})["digest"]
        check(0 < count(text) <= 1500, "spill digest budget")
        digest = catalogue(text, expected)
        for i, (batch, snap) in enumerate(zip(batches, snaps[1:], strict=True)):
            expected_diff = compact_diff(i + 2, snap["moved"], digest)
            check(expected_diff["other"][0] == (2, 3, 1)[i], "missing spill or typed change")
            check(isinstance(expected_diff["k"][1], str) == (i == 2), "wrong endpoint types")
            result = ask({"patch": [["n", "Units", 0, 0, batch[0][3]]]})
            check(result["state"] == snap["state"], f"batch {i}: state mismatch")
            check(parse(result["diff"]) == expected_diff, f"batch {i}: {result['diff']}")
    print("M4 spill growth/shrink, tagged endpoints and UTF-8 commitment: OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--already-built", action="store_true",
                        help="reuse the binaries just built by the M4 gate in this profile")
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    main(built_executable if args.already_built else build, args.oracle_only)
