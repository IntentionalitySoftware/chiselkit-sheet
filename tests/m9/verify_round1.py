"""M9 verify round 1 (CHIS-88): regression cases for breaks found beyond the M9 gate.

    python3 -B tests/m9/build.py            # once: m8-native and target/m5/wasm/tier3_xlsx.wasm
    python3 -B tests/m9/verify_round1.py    # every case on native and Node; exit 1 on any failure

Each case runs on the production session API (m8-native, tier3_xlsx.wasm on Node) in its own
process, exactly as tests/m9/register_check.py runs a register entry: a 4 GiB address-space
limit, a 10 s wall clock, a warm-up book and the m9.md §1 per-call bound (2 s native, 5 s WASM).
A case fails on a trap, a hang, a slow apply, or an A1 value outside its accepted values.
"""

import struct
import sys
from concurrent.futures import ThreadPoolExecutor

import register_check as rc


def num(x):
    return ["number", struct.pack(">d", x).hex()]


def err(code):
    return ["error", code]


ANY_ERROR = "any error"

# (id, class, A1 formula, accepted A1 values, Excel source / note)
CASES = [
    # m9.md §1: no input may panic or abort. A recursive LAMBDA bound by LET recurses on the
    # host stack: tier3_xlsx.wasm traps (stack exhaustion) from about 700 levels; native
    # m8-native aborts on its 1 GiB evaluation stack at 1E7; pristine native traps at 700.
    # Excel: the LAMBDA operand stack is 1,024 entries, so recursion is limited to
    # 1024/(parameters+1) calls (341 here) and deeper recursion is #NUM! ("If you call a
    # LAMBDA function from within itself and the call is circular, Excel returns a #NUM!
    # error", LAMBDA help; limit per Microsoft, techcommunity.microsoft.com
    # /discussions/excelgeneral/lambda-recursive-lists-and-understanding-recursion-limits-of-lambda/2199690).
    ("lambda-recursion-1e3", "crash: unbounded LAMBDA recursion",
     "=LET(f,LAMBDA(f,n,IF(n=0,0,f(f,n-1)+1)),f(f,1000))", [err("#NUM!"), num(1000)],
     "Excel #NUM! past 1024/(2+1) levels; native's exact 1000 accepted pending a recursion-limit ruling"),
    ("lambda-recursion-1e7", "crash: unbounded LAMBDA recursion",
     "=LET(f,LAMBDA(f,n,IF(n=0,0,f(f,n-1)+1)),f(f,10000000))", [err("#NUM!")],
     "Excel #NUM! past 1024/(2+1) levels"),
    # m9.md §1 bounded, typed refusal. check_array_size multiplies rows * columns in usize, which
    # wraps on wasm32: 1048576 * 4096 = 2^32 = 0, so the 1E6 MAX_SIZE check passes and the
    # constructor allocates. Native (64-bit) answers #ERROR!, as pristine native does. The M9
    # fuzz runs on native only, so it never sees the wasm32 wrap.
    ("wasm32-size-wrap-sequence", "crash: wasm32 usize overflow in check_array_size",
     "=SUM(SEQUENCE(1048576,4096))", [err("#ERROR!")], "native and pristine native #ERROR!"),
    ("wasm32-size-wrap-randarray", "crash: wasm32 usize overflow in check_array_size",
     "=SUM(RANDARRAY(1048576,16384))", [err("#ERROR!")], "native and pristine native #ERROR!"),
    ("wasm32-size-wrap-expand", "crash: wasm32 usize overflow in check_array_size",
     "=SUM(EXPAND(1,1048576,16384,1))", [err("#ERROR!")], "native #ERROR!"),
    ("wasm32-size-wrap-makearray", "hang: wasm32 usize overflow in check_array_size",
     "=SUM(MAKEARRAY(1048576,16384,LAMBDA(r,c,1)))", [err("#ERROR!")], "native and pristine native #ERROR!"),
    # m9.md §1: no call may attempt a multi-GiB allocation, and every call answers within the
    # bound. An operator broadcasts a column against a row with no size check: 1E6 x 1E3 = 1E9
    # elements aborts native allocation under 4 GiB and hangs on WASM; 1E5 x 1E3 takes ~21 s on
    # WASM. Constructors are capped at 1E6 elements (check_array_size); operators are not.
    ("broadcast-1e9", "crash/hang: unbounded operator broadcasting",
     "=SUM(SEQUENCE(1000000)*SEQUENCE(1,1000))", [num(500000500000 * 500500), ANY_ERROR],
     "exact sum, or a typed refusal"),
    ("broadcast-1e8", "hang: unbounded operator broadcasting",
     "=SUM(SEQUENCE(100000)*SEQUENCE(1,1000))", [num(5000050000 * 500500), ANY_ERROR],
     "exact sum, or a typed refusal"),
    # m9.md §6.5 (round 2): a text formula result longer than 32,767 characters is #VALUE!, as in
    # Excel ("REPT, & and the like"). Only & and REPT are capped; these return the long text.
    # Excel: CONCAT and TEXTJOIN "If the resulting string exceeds 32767 characters (cell limit),
    # ... returns the #VALUE! error" (Microsoft support, CONCAT function and TEXTJOIN function).
    ("text-cap-concat", "limit: text results over 32,767 characters",
     '=LEN(CONCAT(REPT("x",32767),"x"))', [err("#VALUE!")], "Excel CONCAT help"),
    ("text-cap-concatenate", "limit: text results over 32,767 characters",
     '=LEN(CONCATENATE(REPT("x",32767),"x"))', [err("#VALUE!")], "Excel cell limit"),
    ("text-cap-textjoin", "limit: text results over 32,767 characters",
     '=LEN(TEXTJOIN(",",TRUE,SEQUENCE(100000)))', [err("#VALUE!")], "Excel TEXTJOIN help"),
    ("text-cap-substitute", "limit: text results over 32,767 characters",
     '=LEN(SUBSTITUTE(REPT("x",32767),"x","xx"))', [err("#VALUE!")], "Excel cell limit"),
    ("text-cap-replace", "limit: text results over 32,767 characters",
     '=LEN(REPLACE(REPT("x",30000),1,0,REPT("y",30000)))', [err("#VALUE!")], "Excel cell limit"),
    ("text-cap-arraytotext", "limit: text results over 32,767 characters",
     '=LEN(ARRAYTOTEXT(SEQUENCE(100000)))', [err("#VALUE!")], "Excel cell limit"),
    ("broadcast-compare-1e9", "hang: unbounded operator broadcasting",
     "=SUM(--(SEQUENCE(100000)>SEQUENCE(1,10000)))", [num(949995000), ANY_ERROR],
     "exact count, or a typed refusal"),
]


def run(case, target):
    ident, _, formula, accepted, _ = case
    kind, cells = rc.session(target, {"cells": {}, "formula": formula}, {"A1": None})
    if kind != "ok":
        return f"{kind}: {str(cells)[:200]}"
    got = cells.get("A1", rc.BLANK)
    if got in accepted or (ANY_ERROR in accepted and got[0] == "error"):
        return None
    return f"A1 = {got}, accepted {accepted}"


def main():
    jobs = [(c, t) for c in CASES for t in rc.TARGETS]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = list(pool.map(lambda j: run(*j), jobs))
    failures = 0
    for (case, target), problem in zip(jobs, results):
        if problem:
            failures += 1
            print(f"FAIL {target} {case[0]} [{case[1]}] {case[2]}: {problem}", flush=True)
    print(f"M9 verify round 1: {failures}/{len(jobs)} checks failed", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
