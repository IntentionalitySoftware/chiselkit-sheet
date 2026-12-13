"""M9 §1 bound for large results (Noggin ruling 2026-12-13, ruling A): a case whose result has
250,000 to 1,000,000 cells (a reshape, a spill, the apply diff at the cap) is graded at no more
than twice pristine's time for the same formula and context, measured in the same run on the same
host, and never more than 10 s. Everything else keeps the per-call bound (2 s native, 5 s WASM).
It is a bound for large results, not a relaxation: pristine itself needs 2.3-3.3 s for
TOCOL(SEQUENCE(1000,1000)), and a candidate still hanging past the bound fails.

Used by tests/m9/fuzz.py (native sweep, dims and random phases) and tests/m9/fuzz_wasm.py (both
targets) to re-grade a case that ran past the per-call bound.
"""

import time

import fuzz_wasm

LOW, HIGH = 250_000, 1_000_000
FACTOR = 2.0
CEILING = 10.0
LARGE_TRIGGER = "=TOCOL(SEQUENCE(1000,1000))"


def size_formula(formula):
    body = formula[1:]
    return f"=ROWS({body})*COLUMNS({body})"


def pristine_size(formula, session):
    """Cells in pristine's result (ROWS*COLUMNS on native pristine, which refuses an oversized
    or wrapping size at once), or None for a refusal, an error or a trap."""
    rc = fuzz_wasm.pristine_rc()
    size = rc.outcome(rc.pristine("native", [*session["context"], ("A1", size_formula(formula))], False))
    return rc.register.number(size[1]) if isinstance(size, list) and size[0] == "number" else None


def pristine_time(formula, session, target):
    """Pristine's outcome and wall time for the formula on `target`."""
    rc = fuzz_wasm.pristine_rc()
    t0 = time.monotonic()
    value = rc.outcome(rc.pristine(target, [*session["context"], ("A1", formula)], False))
    return value, time.monotonic() - t0


def bound_for(formula, session, target):
    """(bound in seconds, why) for a large result, or None when the per-call bound applies."""
    cells = pristine_size(formula, session)
    if cells is None or not LOW <= cells <= HIGH:
        return None
    value, seconds = pristine_time(formula, session, target)
    if value in ("trap", "hang"):
        return None
    bound = min(CEILING, max(fuzz_wasm.BOUND[target], FACTOR * seconds))
    return bound, f"{int(cells):,} cells; pristine {target} {seconds:.2f} s"


def regrade(formula, session, target, argv=None):
    """Re-run a case that exceeded the per-call bound under the large-result bound: the case's
    outcome as fuzz_wasm.judge gives it, ('fail', 'hang', ...) past the bound."""
    found = bound_for(formula, session, target)
    if found is None:
        return "fail", "hang", f"no answer within {fuzz_wasm.BOUND[target]:g} s (not a large result)"
    bound, why = found
    host = fuzz_wasm.Host((argv or fuzz_wasm.CANDIDATE)[target], session)
    try:
        t0 = time.monotonic()
        responses = host.eval(formula, t0 + bound)
        took = time.monotonic() - t0 - host.slack
        outcome = fuzz_wasm.judge(responses)
    except fuzz_wasm.Hang:
        return "fail", "hang", f"no answer within the large-result bound {bound:.2f} s ({why})"
    except fuzz_wasm.Died as died:
        return "fail", "trap", str(died)
    finally:
        host.kill()
    if outcome[0] != "fail":
        print(f"  LARGE {target} {formula[:120]}: {took:.2f} s within {bound:.2f} s ({why})", flush=True)
    return outcome


def controls():
    """The large-result bound bites: TOCOL(SEQUENCE(1000,1000)) is a large result and a refusal,
    a scalar or a result under 250,000 cells is not; a host hanging on the large case still
    fails; one answering after the per-call bound but within the large bound passes."""
    session = fuzz_wasm.session_shape()
    problems = []
    for formula, large in ((LARGE_TRIGGER, True), ("=SEQUENCE(1048576,4096)", False), ("=SEQUENCE(1000,1001)", False),
                           ("=SEQUENCE(400,400)", False), ("=SUM(SEQUENCE(1000,1000))", False)):
        found = bound_for(formula, session, "native")
        if (found is not None) != large:
            problems.append(f"{formula}: large-result bound {found}, expected {'one' if large else 'none'}")
    found = bound_for(LARGE_TRIGGER, session, "native")
    mock = lambda fault, *value: {"native": ["node", str(fuzz_wasm.MOCK), fault, LARGE_TRIGGER, *value]}
    if found:
        bound, why = found
        if not fuzz_wasm.BOUND["native"] < bound <= CEILING:
            problems.append(f"{LARGE_TRIGGER}: bound {bound:.2f} s outside ({fuzz_wasm.BOUND['native']:g}, {CEILING:g}] ({why})")
        hung = regrade(LARGE_TRIGGER, session, "native", mock("hang"))
        if hung[:2] != ("fail", "hang"):
            problems.append(f"a host hanging on {LARGE_TRIGGER} passes the large-result bound: {hung}")
        slow = int(1000 * (fuzz_wasm.BOUND["native"] + bound) / 2)
        if bound - fuzz_wasm.BOUND["native"] >= 0.5:
            passed = regrade(LARGE_TRIGGER, session, "native", mock("slow", str(slow)))
            if passed[0] == "fail":
                problems.append(f"a host answering in {slow} ms (bound {bound:.2f} s) fails: {passed}")
        print(f"control large-result: {LARGE_TRIGGER} bound {bound:.2f} s ({why}); a hang fails; "
              f"{slow} ms passes", flush=True)
    for problem in problems:
        print(f"control large-result FAILED: {problem}", flush=True)
    print(f"M9 fuzz large-result controls {'OK' if not problems else 'FAILED'}", flush=True)
    return not problems
