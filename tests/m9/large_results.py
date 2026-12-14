"""M9 §1 hang ceiling for large results (David 2026-12-13, CREW.md: hangs get a ceiling, never a
speed target): a case whose result has 250,000 to 1,000,000 cells (a reshape, a spill, the apply
diff at the cap) passes if it answers within 30 s, a ceiling generous enough never to flake.
Everything else keeps the per-call bound (2 s native, 5 s WASM), re-run alone on a fresh host
once the parallel pass is over so that a loaded runner cannot fail a fast call. A candidate still
hanging past the ceiling, or past the per-call bound when re-run alone, fails.

Used by tests/m9/fuzz.py (native sweep, dims and random phases) and tests/m9/fuzz_wasm.py (both
targets) to re-grade a case that ran past the per-call bound.
"""

import time

import fuzz_wasm

LOW, HIGH = 250_000, 1_000_000
CEILING = 30.0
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


def large(formula, session):
    """The cell count of a large result, or None when the per-call bound applies."""
    cells = pristine_size(formula, session)
    return cells if cells is not None and LOW <= cells <= HIGH else None


def regrade(formula, session, target, argv=None):
    """Re-run alone, on a fresh host, a case that exceeded the per-call bound: under the
    large-result ceiling when its result is large, else under the same per-call bound (a loaded
    runner can push a 0.4 s call past 2 s; a true hang or a slow call fails alone too). The
    case's outcome as fuzz_wasm.judge gives it, ('fail', 'hang', ...) past the bound."""
    cells = large(formula, session)
    bound = CEILING if cells is not None else fuzz_wasm.BOUND[target]
    host = fuzz_wasm.Host((argv or fuzz_wasm.CANDIDATE)[target], session)
    try:
        t0 = time.monotonic()
        responses = host.eval(formula, t0 + bound)
        took = time.monotonic() - t0 - host.slack
        outcome = fuzz_wasm.judge(responses)
    except fuzz_wasm.Hang:
        if cells is None:
            return "fail", "hang", f"no answer within {bound:g} s, again when re-run alone (not a large result)"
        return "fail", "hang", f"no answer within the {CEILING:g} s large-result ceiling ({int(cells):,} cells)"
    except fuzz_wasm.Died as died:
        return "fail", "trap", str(died)
    finally:
        host.kill()
    if outcome[0] != "fail":
        what = f"({int(cells):,} cells)" if cells is not None else "re-run alone"
        print(f"  {'LARGE' if cells is not None else 'ALONE'} {target} {formula[:120]}: {took:.2f} s within "
              f"{bound:g} s {what}", flush=True)
    return outcome


def controls():
    """The ceiling bites: TOCOL(SEQUENCE(1000,1000)) is a large result, a refusal, a scalar over
    the cap and a 160,000-cell result are not; a host hanging on the large case still fails, and
    one answering after the per-call bound but within the ceiling passes."""
    session = fuzz_wasm.session_shape()
    problems = []
    for formula, want in ((LARGE_TRIGGER, True), ("=SEQUENCE(1048576,4096)", False), ("=SEQUENCE(1000,1001)", False),
                          ("=SEQUENCE(400,400)", False), ("=SUM(SEQUENCE(1000,1000))", False)):
        if (large(formula, session) is not None) != want:
            problems.append(f"{formula}: large result {large(formula, session)}, expected {'one' if want else 'none'}")
    mock = lambda fault, *value: {"native": ["node", str(fuzz_wasm.MOCK), fault, LARGE_TRIGGER, *value]}
    hung = regrade(LARGE_TRIGGER, session, "native", mock("hang"))
    if hung[:2] != ("fail", "hang"):
        problems.append(f"a host hanging on {LARGE_TRIGGER} passes the large-result ceiling: {hung}")
    slow = 4000
    passed = regrade(LARGE_TRIGGER, session, "native", mock("slow", str(slow)))
    if passed[0] == "fail":
        problems.append(f"a host answering in {slow} ms fails under the {CEILING:g} s ceiling: {passed}")
    print(f"control large-result: {LARGE_TRIGGER} is large; a hang fails at {CEILING:g} s; {slow} ms passes", flush=True)
    for problem in problems:
        print(f"control large-result FAILED: {problem}", flush=True)
    print(f"M9 fuzz large-result controls {'OK' if not problems else 'FAILED'}", flush=True)
    return not problems
