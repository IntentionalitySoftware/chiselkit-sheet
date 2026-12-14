"""M9b §1 keyed draws and dynamic leaves: a whole-column expression draws RAND, reads NOW and
follows INDIRECT/OFFSET exactly as its bounded twin does.

    python3 -B tests/m9/build.py                 # once: m8-native and tier3_xlsx.wasm
    python3 -B tests/m9b/keyed.py --oracle-only  # the detector's control
    python3 -B tests/m9b/keyed.py                # every pair on native and WASM

Pristine's RAND is not seeded, so parity.py cannot grade volatile functions. Here the reference is
the candidate's own bounded twin (every whole column cut to A1:A5) in the same session shape: for
these formulas the blank rows past the used range cannot change the value, so the whole-column
form must answer the twin's value bit for bit, on native and on WASM. A draw made in an arm the
evaluation does not take, or made twice because a pre-evaluation was abandoned and redone, moves
every later draw of the cell's keyed stream (host_entropy.rs) and fails the pair. Pairs with a
follow-up edit also check that an INDIRECT or OFFSET leaf still makes its dependency edge: after
the edit both forms must recompute to the same value.
"""

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tests/m9"))
import register_check as rc  # noqa: E402

FIVE = [(f"A{i}", str(i)) for i in range(1, 6)] + [("D1", "TRUE"), ("D2", "7"), ("B1", "3"), ("B2", "4"),
                                                  ("D3", "2")]
# (id, whole-column formula in H1, bounded twin, follow-up edits)
PAIRS = [
    ("dormant-arm", "=SUM(IF(D1,A:A*0,SUM(RAND())))+RAND()", "=SUM(IF(D1,A1:A5*0,SUM(RAND())))+RAND()", []),
    ("dormant-arm-randbetween", "=SUM(IF(D1,A:A,RANDBETWEEN(1,9)))+RAND()",
     "=SUM(IF(D1,A1:A5,RANDBETWEEN(1,9)))+RAND()", []),
    ("dormant-iferror", "=SUM(IFERROR(D2,A:A*SUM(RAND())))+RAND()", "=SUM(IFERROR(D2,A1:A5*SUM(RAND())))+RAND()", []),
    ("taken-iferror", "=SUM(IFERROR(1/0,A:A*SUM(RAND())))+RAND()", "=SUM(IFERROR(1/0,A1:A5*SUM(RAND())))+RAND()",
     []),
    ("dormant-choose", "=SUM(CHOOSE(1,A:A,SUM(RAND())))+RAND()", "=SUM(CHOOSE(1,A1:A5,SUM(RAND())))+RAND()", []),
    ("dormant-switch", "=SUM(SWITCH(2,1,SUM(RAND()),2,A:A))+RAND()", "=SUM(SWITCH(2,1,SUM(RAND()),2,A1:A5))+RAND()",
     []),
    ("dormant-ifs", "=SUM(IFS(D1,A:A*2,TRUE,SUM(RAND())))+RAND()", "=SUM(IFS(D1,A1:A5*2,TRUE,SUM(RAND())))+RAND()",
     []),
    ("abandoned-pre-evaluation", "=SUM(A:A*SUM(RAND())+@C:C)+RAND()", "=SUM(A1:A5*SUM(RAND())+@C1:C5)+RAND()", []),
    # IFERROR/IFNA over an empty cell: a pre-evaluation that gives up after drawing would draw
    # again (CHIS-89 re-pin review of 6da3937).
    ("abandoned-iferror-empty", "=SUM(A:A*SUM(RAND())+IFERROR(D9,A:A))+RAND()",
     "=SUM(A1:A5*SUM(RAND())+IFERROR(D9,A1:A5))+RAND()", []),
    ("abandoned-ifna-empty", "=SUM(A:A*SUM(RAND())+IFNA(D9,A:A))+RAND()",
     "=SUM(A1:A5*SUM(RAND())+IFNA(D9,A1:A5))+RAND()", []),
    ("iferror-array-value", "=SUM(A:A*SUM(RAND())+IFERROR(D1:D2,A:A))+RAND()",
     "=SUM(A1:A5*SUM(RAND())+IFERROR(D1:D2,A1:A5))+RAND()", []),
    # The empty value stands in as a read of an empty cell below the cut (b4ebe32): filling the
    # original cell later must recompute both forms alike.
    ("empty-then-filled", "=SUM(A:A*IFERROR(D9,1)*SUM(RAND()))+RAND()",
     "=SUM(A1:A5*IFERROR(D9,1)*SUM(RAND()))+RAND()", [("D9", "5"), ("D9", "=1/0"), ("D9", "2")]),
    ("implicit-empty-then-filled", "=SUM(A:A*(1+@C:C))", "=SUM(A1:A5*(1+@C1:C5))", [("C1", "4")]),
    ("inline-once", "=SUM(A:A*SUM(RAND()))+RAND()", "=SUM(A1:A5*SUM(RAND()))+RAND()", []),
    ("tree-order", "=SUM(A:A*SUM(RAND())-SUM(RAND())*A:A)+SUM(A:A*MAX(RAND(),RAND()))+RAND()",
     "=SUM(A1:A5*SUM(RAND())-SUM(RAND())*A1:A5)+SUM(A1:A5*MAX(RAND(),RAND()))+RAND()", []),
    ("taken-arm", "=SUM(IF(D1,A:A*SUM(RAND()),0))+RAND()", "=SUM(IF(D1,A1:A5*SUM(RAND()),0))+RAND()", []),
    ("randbetween-operand", "=SUMPRODUCT(A:A*RANDBETWEEN(1,9))+RAND()", "=SUMPRODUCT(A1:A5*RANDBETWEEN(1,9))+RAND()",
     []),
    ("now", "=SUM(A:A*NOW())+SUM(A:A*SUM(NOW(),RAND()))", "=SUM(A1:A5*NOW())+SUM(A1:A5*SUM(NOW(),RAND()))", []),
    ("indirect-edge", "=SUM(A:A*SUM(INDIRECT(\"B1:B2\")))", "=SUM(A1:A5*SUM(INDIRECT(\"B1:B2\")))",
     [("B2", "40")]),
    ("indirect-built-edge", "=SUMPRODUCT(A:A*INDIRECT(\"B\"&D3))", "=SUMPRODUCT(A1:A5*INDIRECT(\"B\"&D3))",
     [("B2", "11"), ("D3", "1"), ("B1", "13")]),
    ("offset-edge", "=SUM(A:A*SUM(OFFSET(B1,0,0,D3,1)))", "=SUM(A1:A5*SUM(OFFSET(B1,0,0,D3,1)))",
     [("D3", "1"), ("B1", "17")]),
]
# The detector's controls: a draw shifted by one, and an edge that is not followed, must be caught.
CONTROL = ("shifted-draw", "=0*RAND()+RAND()", "=RAND()")
EDGE = ("edge", "=SUM(INDIRECT(\"B1:B2\"))", [("B2", "40")])


def value(target, formula, after=()):
    """H1 after the book and the formula, then after each follow-up edit (one batch each)."""
    host = rc.Host(target)
    try:
        handle = host.call({"op": "create", "clock_ms": "0", "seed": "1"})["ok"]["handle"]
        seen = []
        for batch in [[*FIVE, ("H1", formula)], *[[edit] for edit in after]]:
            edits = [{"ref": r, "input": t} for r, t in batch]
            applied = host.call({"op": "apply", "handle": handle, "clock_ms": "1700000000000", "seed": "7",
                                 "edits": edits})
            if "ok" not in applied:
                return f"refused {applied}"
            read = host.call({"op": "read", "handle": handle, "ref": "H1", "limit": 1, "formulas": False})
            seen.append(read["ok"]["values"][0][0])
        return seen
    except EOFError as died:
        return f"died {str(died)[-200:]}"
    finally:
        host.proc.kill()
        host.proc.wait()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    for path in (rc.M8_NATIVE, rc.MODULE):
        if not path.is_file():
            raise SystemExit(f"candidate missing: {path.relative_to(ROOT)} (run python3 -B tests/m9/build.py)")
    name, shifted, plain = CONTROL
    if value("native", shifted) == value("native", plain):
        print(f"M9b FAIL keyed control: {name} is not detected")
        return 1
    _, formula, after = EDGE
    seen = value("native", formula, after)
    if not (isinstance(seen, list) and seen[0] != seen[1]):
        print(f"M9b FAIL keyed control: the follow-up edit does not reach INDIRECT's precedent: {seen}")
        return 1
    print("M9b keyed controls OK (a draw shifted by one is detected; a follow-up edit recomputes INDIRECT)")
    if args.oracle_only:
        return 0
    failures = 0
    for target in rc.TARGETS:
        for name, whole, twin, after in PAIRS:
            got, want = value(target, whole, after), value(target, twin, after)
            if got != want:
                failures += 1
                print(f"M9b FAIL keyed {target} {name}: {whole} = {got}, twin {twin} = {want}")
    print(f"M9b keyed candidate: {failures}/{2 * len(PAIRS)} pairs failed (native, wasm)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
