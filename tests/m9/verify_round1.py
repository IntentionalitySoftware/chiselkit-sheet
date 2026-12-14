"""M9 verify round 1 (CHIS-88) as a gate step: LAMBDA recursion depth, wasm32 array sizes and
operator broadcasting (docs/contracts/m9.md §1, Noggin rulings 2026-12-13).

    python3 -B tests/m9/build.py                         # once: m8-native and tier3_xlsx.wasm
    python3 -B tests/m9/verify_round1.py --oracle-only   # the generators' own controls
    python3 -B tests/m9/verify_round1.py                 # every case on native and Node

The deviations from pristine (recursion past Excel's limit, the wasm32 wrap, broadcasts past the
cap) are register entries (tests/m9/excel_deviations.toml), graded there against the cut pristine
reference. This step grades what the register cannot: values below the limits that must still
compute, the same answer on native and WASM for every case, and seeded generators for LAMBDA/LET
recursion depth and broadcast size. Each case runs on the production session API in its own
process, as register_check.py runs an entry (4 GiB, 10 s, the §1 per-call bound).
"""

import argparse
import os
import random
import re
import struct
import sys
from concurrent.futures import ThreadPoolExecutor

import register_check as rc

CAP = 1_000_000
# The sheet's dimensions: SEQUENCE past them is #VALUE! in pristine and the candidate alike
# (check_array_size), so a broadcast operand never exceeds them.
SHEET_ROWS, SHEET_COLS = 1_048_576, 16_384
EXCEL_STACK = 1024


def num(x):
    return ["number", struct.pack(">d", float(x)).hex()]


NUM = ["error", "#NUM!"]
CAPPED = ["error", "#ERROR!"]


def limit(params):
    """Excel's LAMBDA recursion limit: its operand stack holds 1,024 entries."""
    return EXCEL_STACK // (params + 1)


# Wrappers around the recursive call: each adds evaluator nesting per LAMBDA level (Noggin ruling
# 2026-12-13, option A: the weighted count lowers the limit of nested bodies deterministically).
WRAPPERS = {"abs": "ABS({})", "if": "IF(TRUE,{},0)", "let": "LET(k,{},k)", "map": "MAP({},LAMBDA(v,v))",
            "lambda": "LAMBDA(v,v)({})", "sum": "SUM({})"}


def lam(params, n, wraps=()):
    """A LET-bound recursive LAMBDA with `params` parameters, applied n+1 levels deep (n..0), its
    recursive call wrapped in `wraps` (innermost first)."""
    extra = [f"x_{i}" for i in range(3, params + 1)]
    names = ",".join(["f", "n", *extra])
    step = f"f({','.join(['f', 'n-1', *extra])})"
    for w in wraps:
        step = WRAPPERS[w].format(step)
    call = ",".join(["f", str(n), *["1"] * len(extra)])
    return f"=LET(f,LAMBDA({names},IF(n=0,0,{step}+1)),f({call}))"


def lambda_expected(params, n, nested=False):
    """Accepted A1 values. The simple body has exactly Excel's limit: the depth n+1 within it
    computes, one past it or deeper is #NUM!. A nested body may stop earlier with #NUM! (its
    weighted limit, graded by lambda_hosts.py) but never computes past Excel's. A depth of exactly
    limit+1 is not graded (n = limit: where the count starts is unruled)."""
    depth, top = n + 1, limit(params)
    if depth <= top:
        return [num(n), NUM] if nested and n > 0 else [num(n)]
    if depth == top + 1:
        return None
    return [NUM]


def broadcast(rows, cols, op):
    """SUM over SEQUENCE(rows) <op> SEQUENCE(1,cols) and its exact value (integers below 2^53)."""
    tri_r, tri_c = rows * (rows + 1) // 2, cols * (cols + 1) // 2
    if op == "*":
        return f"=SUM(SEQUENCE({rows})*SEQUENCE(1,{cols}))", tri_r * tri_c
    if op == "+":
        return f"=SUM(SEQUENCE({rows})+SEQUENCE(1,{cols}))", cols * tri_r + rows * tri_c
    if op == "-":
        return f"=SUM(-(SEQUENCE({rows})-SEQUENCE(1,{cols})))", rows * tri_c - cols * tri_r
    if op == ">":
        return f"=SUM(--(SEQUENCE({rows})>SEQUENCE(1,{cols})))", sum(min(i - 1, cols) for i in range(1, rows + 1))
    if op == "=":
        return f"=SUM(--(SEQUENCE({rows})=SEQUENCE(1,{cols})))", min(rows, cols)
    raise ValueError(op)


def broadcast_expected(rows, cols, op):
    formula, exact = broadcast(rows, cols, op)
    assert abs(exact) < 2**53
    return formula, ([num(exact)] if rows * cols <= CAP else [CAPPED, num(exact)])


# (id, A1 formula, context cells, accepted A1 values)
FIXED = [
    *[(f"lambda-p{p}-n{n}", lam(p, n), {}, lambda_expected(p, n))
      for p, n in ((2, 0), (2, 255), (2, 300), (2, 340), (3, 254), (3, 255), (4, 203), (5, 169))],
    # The same depths with more stack per level: the depth bound must fit every WASM stack.
    ("lambda-nested-p2-n340", lam(2, 340, ("if", "sum", "sum", "sum")), {}, lambda_expected(2, 340, True)),
    ("lambda-let-p2-n340", lam(2, 340, ("let",)), {}, lambda_expected(2, 340, True)),
    ("lambda-nested-p2-n342", lam(2, 342, ("abs",) * 16), {}, lambda_expected(2, 342, True)),
    ("lambda-nested-p3-n1000", lam(3, 1000, ("map", "lambda")), {}, lambda_expected(3, 1000, True)),
    # Constructors at the cap and wasm32 multiples below it compute on both targets.
    ("sequence-at-cap", "=SUM(SEQUENCE(1000,1000))", {}, [num(500000500000)]),
    ("sequence-2e16-rows", "=SUM(SEQUENCE(65536,15))", {}, [num(65536 * 15 * (65536 * 15 + 1) // 2)]),
    ("makearray-at-cap", "=SUM(MAKEARRAY(1000,1000,LAMBDA(r,c,1)))", {}, [num(CAP)]),
    ("expand-wrap-half", "=SUM(EXPAND(1,524288,8192,1))", {}, [CAPPED]),
    # Broadcasts at the cap compute exactly; whole-column operands over sparse columns are
    # bounded by the stored cells and still compute, as in pristine and Excel.
    ("broadcast-at-cap", *broadcast_expected(1000, 1000, "*")[:1], {}, broadcast_expected(1000, 1000, "*")[1]),
    # A real overrun at the sheet's last column: 62 x 16,384 = 1,015,808 elements.
    ("broadcast-sheet-edge-overrun", *broadcast_expected(62, SHEET_COLS, ">")[:1], {},
     broadcast_expected(62, SHEET_COLS, ">")[1]),
    ("whole-column-product", "=SUMPRODUCT((B:B>0)*(C:C))", {"B1": "2", "C1": "3"}, [num(3)]),
    ("whole-columns-times-one", "=SUM((B:K)*1)", {"B1": "2", "C1": "3"}, [num(5)]),
    ("whole-column-unary", "=SUM(-(B:B))", {"B1": "2"}, [num(-2)]),
]


def generated(seed, count):
    rng = random.Random(seed)
    cases = []
    for i in range(count):
        params = rng.choice((2, 3, 4, 5))
        top = limit(params)
        n = rng.choice((rng.randrange(0, top), rng.randrange(top + 1, 3 * top), rng.choice((10**4, 10**6, 10**7))))
        wraps = tuple(rng.choice(sorted(WRAPPERS)) for _ in range(rng.choice((0, 0, 1, 2, 4, 8, 16))))
        want = lambda_expected(params, n, bool(wraps))
        if want is not None:
            cases.append((f"gen-lambda-{i}", lam(params, n, wraps), {}, want))
    for i in range(count):
        op = rng.choice("*+->=")
        if rng.random() < 0.5:
            rows = rng.randrange(CAP // SHEET_COLS + 2, 2000)
            cols = max(1, CAP // rows + rng.choice((-2, -1, 0, 1, 2)))
        else:
            rows, cols = rng.randrange(1, 3000), rng.randrange(1, 3000)
        if rows > SHEET_ROWS or cols > SHEET_COLS or rows * cols > 50 * CAP:
            continue
        formula, want = broadcast_expected(rows, cols, op)
        cases.append((f"gen-broadcast-{i}-{rows}x{cols}{op}", formula, {}, want))
    return cases


def controls():
    """The generators' own expectations, checked without any candidate."""
    assert limit(2) == 341 and limit(3) == 256 and limit(4) == 204
    assert lambda_expected(2, 340) == [num(340)] and lambda_expected(2, 342) == [NUM]
    assert lambda_expected(2, 254) == [num(254)] and lambda_expected(2, 341) is None
    assert lambda_expected(2, 300, True) == [num(300), NUM] and lambda_expected(2, 342, True) == [NUM]
    assert lam(2, 4, ("abs", "let")) == "=LET(f,LAMBDA(f,n,IF(n=0,0,LET(k,ABS(f(f,n-1)),k)+1)),f(f,4))"
    assert lam(3, 5) == "=LET(f,LAMBDA(f,n,x_3,IF(n=0,0,f(f,n-1,x_3)+1)),f(f,5,1))"
    for rows, cols in ((3, 4), (7, 5), (1, 9)):
        grid = [(i, j) for i in range(1, rows + 1) for j in range(1, cols + 1)]
        assert broadcast(rows, cols, "*")[1] == sum(i * j for i, j in grid)
        assert broadcast(rows, cols, "+")[1] == sum(i + j for i, j in grid)
        assert broadcast(rows, cols, "-")[1] == sum(-(i - j) for i, j in grid)
        assert broadcast(rows, cols, ">")[1] == sum(i > j for i, j in grid)
        assert broadcast(rows, cols, "=")[1] == sum(i == j for i, j in grid)
    assert broadcast_expected(1000, 1001, "*")[1][0] == CAPPED
    # Generated operands stay within the sheet, and the generator still draws real overruns of
    # the cap (graded #ERROR! first) as well as broadcasts within it.
    dims = [tuple(map(int, re.match(r"gen-broadcast-[0-9]+-([0-9]+)x([0-9]+)", c[0]).groups()))
            for s in range(200) for c in generated(s, 24) if c[0].startswith("gen-broadcast-")]
    assert all(r <= SHEET_ROWS and c <= SHEET_COLS for r, c in dims), max(dims, key=lambda d: d[1])
    assert any(r * c > CAP for r, c in dims) and any(r * c <= CAP for r, c in dims)
    assert broadcast_expected(62, SHEET_COLS, ">")[1][0] == CAPPED
    assert broadcast_expected(1000, 1000, "*")[1] == [num(500500 * 500500)]
    # A grader that accepted a trap, a mismatch between targets or a value outside the list
    # would be no gate: each must fail.
    assert grade(("ok", {"A1": num(1)}), ("ok", {"A1": num(1)}), [num(1)]) == []
    assert grade(("trap", "x"), ("ok", {"A1": num(1)}), [num(1)])
    assert grade(("ok", {"A1": num(1)}), ("ok", {"A1": num(2)}), [num(1), num(2)])
    assert grade(("ok", {"A1": NUM}), ("ok", {"A1": NUM}), [num(1)])
    assert grade(("slow", "x"), ("ok", {"A1": num(1)}), [num(1)])


def run(case, target):
    _, formula, cells, _ = case
    return rc.session(target, {"cells": cells, "formula": formula}, {"A1": None, **dict.fromkeys(cells)})


def grade(native, wasm, accepted):
    problems = []
    for target, result in (("native", native), ("wasm", wasm)):
        kind, cells = result
        if kind != "ok":
            problems.append(f"{target} {kind}: {str(cells)[:160]}")
        elif cells.get("A1", rc.BLANK) not in accepted:
            problems.append(f"{target} A1 = {cells.get('A1', rc.BLANK)}, accepted {accepted}")
    if native[0] == wasm[0] == "ok" and native[1].get("A1") != wasm[1].get("A1"):
        problems.append(f"native {native[1].get('A1')} != wasm {wasm[1].get('A1')}")
    return problems


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--oracle-only", action="store_true")
    p.add_argument("--seed", type=int, default=int(os.environ.get("M9_SEED", "9009")))
    p.add_argument("--count", type=int, default=int(os.environ.get("M9_ROUND1_CASES", "24")))
    args = p.parse_args()
    controls()
    cases = FIXED + generated(args.seed, args.count)
    if args.oracle_only:
        print(f"M9 round-1 controls OK ({len(FIXED)} fixed cases, {len(cases) - len(FIXED)} generated, seed {args.seed})")
        return 0
    jobs = [(c, t) for c in cases for t in rc.TARGETS]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        settled = rc.settle(jobs, pool.map(lambda j: run(*j), jobs), lambda j: run(*j), lambda j: f"{j[1]} {j[0][0]}")
        results = dict(zip(((c[0], t) for c, t in jobs), settled))
    failing = 0
    for case in cases:
        problems = grade(results[case[0], "native"], results[case[0], "wasm"], case[3])
        if problems:
            failing += 1
            print(f"FAIL {case[0]} {case[1][:90]}: {'; '.join(problems)}", flush=True)
    print(f"M9 round-1 candidate: {failing}/{len(cases)} cases failed (native, wasm; seed {args.seed})", flush=True)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
