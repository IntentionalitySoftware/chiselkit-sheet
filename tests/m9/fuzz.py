"""M9 fuzz gate (P0, crash and hang class) over the 497-name pristine registry.

    python3 tests/m9/fuzz.py [controls|candidate|wasm|all] [--m9-fuzz] [--cases N] [--jobs J] [--bound-ms MS]
                             [--wasm-per-fn K] [--wasm-random N] [--no-build]

Builds crates/diff-harness/m9/fuzz in release (CARGO_TARGET_DIR=$ROOT/target).
controls: the checker against mock engines (oracle side, must pass), then the WASM
leg against mock session hosts (tests/m9/fuzz_wasm.py controls).
candidate: the production session API of the current fork: a deterministic
sweep of every registry function x hostile argument tuples (resumed after each
hang, allocation abort or crash, skipping that function; a case past the bound is re-run alone
on a fresh session host, under the same bound or, when its result has 250,000 to 1,000,000
cells, under the 30 s hang ceiling, and when it answers the sweep continues with that function), the dimension cases (array
constructors sized across the wasm32 usize wrap, resumed after each fatal case), then random proptest
formulas seeded from M9_SEED in J parallel jobs. In every phase a failure whose formula needs
absurd arguments (fuzz_wasm.absurd) is listed as a known gap, not gated, and the sweep goes on
with that function. --m9-fuzz multiplies the random
budget by 20, or runs M9_FUZZ_SECONDS of wall clock when that is set.
wasm: the WASM leg (tests/m9/fuzz_wasm.py): a sample of the generator's sweep seeded
from M9_SEED (K of the 168 cases per function, --wasm-per-fn K or M9_FUZZ_WASM_PER_FN,
default 84; 0 or --m9-fuzz runs all of it), its dimension cases and N seeded random
formulas (--wasm-random N or M9_FUZZ_WASM_RANDOM, default 3000; x20 with --m9-fuzz) on
target/m5/wasm/tier3_xlsx.wasm (Node) and m8-native, with the native checks plus
WASM == native for every case (or each target == its own pristine where pristine
splits). Requires python3 -B tests/m9/build.py.
Env: M9_SEED (default 9009), M9_FUZZ_CASES (random cases, default 150000),
M9_FUZZ_BOUND_MS (per-case bound, default 2000), M9_FUZZ_AS_GIB (default 4)."""

import json
import os
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fuzz_wasm  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CRATE = ROOT / "crates/diff-harness/m9/fuzz"
BINARY = ROOT / "target/release/m9-fuzz"
AS_BYTES = int(os.environ.get("M9_FUZZ_AS_GIB", "4")) << 30
BOUND_MS = int(os.environ.get("M9_FUZZ_BOUND_MS", "2000"))
if "--bound-ms" in sys.argv:
    BOUND_MS = int(sys.argv[sys.argv.index("--bound-ms") + 1])


def limit():
    resource.setrlimit(resource.RLIMIT_AS, (AS_BYTES, AS_BYTES))


def run(args, timeout, progress=None):
    env = dict(os.environ, M9_FUZZ_AS_BYTES=str(AS_BYTES), M9_FUZZ_BOUND_MS=str(BOUND_MS))
    if progress:
        env["M9_FUZZ_PROGRESS"] = str(progress)
    try:
        out = subprocess.run([BINARY, *args], env=env, preexec_fn=limit, capture_output=True,
                             text=True, timeout=timeout)
        return out.returncode, out.stdout, out.stderr
    except subprocess.TimeoutExpired as error:
        return "timeout", error.stdout or "", error.stderr or ""


def tagged(stdout, tag):
    return [json.loads(line[len(tag) + 1:]) for line in stdout.splitlines() if line.startswith(tag + " ")]


def unreported(code, stderr, progress):
    """A death the process could not report itself: attribute it to the running case."""
    try:
        case = json.loads(Path(progress).read_text())
    except (OSError, ValueError):
        case = {"phase": "?", "case": None, "fn": "?", "formula": "?"}
    kind = "hang" if code == "timeout" else f"crash (exit {code})"
    case.update(kind=kind, detail=stderr.strip().splitlines()[-1] if stderr.strip() else "")
    return case


def build():
    t = time.time()
    subprocess.run(["cargo", "build", "--release", "--locked", "--manifest-path", CRATE / "Cargo.toml"],
                   env=dict(os.environ, CARGO_TARGET_DIR=str(ROOT / "target")), check=True)
    print(f"M9 fuzz build: {time.time() - t:.1f}s")


def controls(jobs):
    t = time.time()
    code, stdout, stderr = run(["controls"], timeout=600)
    sys.stdout.write(stdout)
    if code != 0 or "M9 fuzz controls OK" not in stdout.splitlines():
        sys.stdout.write(stderr[-4000:])
        print(f"M9 fuzz controls FAILED (exit {code})")
        return False
    print(f"M9 fuzz controls OK ({time.time() - t:.1f}s)", flush=True)
    return gap_controls() and fuzz_wasm.controls(jobs)


def gap(failure, label):
    """David 2026-12-13 (CREW.md), extended to the native phases by Noggin 2026-12-13: a failure
    whose formula needs absurd arguments (fuzz_wasm.absurd: a number of 1E15 or more, a dimension
    or count of 1E6 or more other than 1,048,576, an inverse distribution's shape or degrees of
    freedom of 1E6 or more, or, except for a trap, its probability within 1E-15 of 0 or 1) is
    listed as a known gap, not gated. Realistic arguments stay gated."""
    if not fuzz_wasm.absurd(failure.get("formula") or "", failure.get("kind")):
        return False
    print(f"  LISTED {label} gap {failure.get('fn')}: {failure['formula'][:160]} -> {failure.get('kind')} "
          f"{str(failure.get('detail', ''))[:200]}", flush=True)
    return True


def gap_controls():
    """A hang on an absurd formula is listed while the same hang on a realistic one is gated."""
    hang = lambda formula: {"fn": "C", "formula": formula, "kind": "hang", "detail": "control"}
    cases = (("=BETAINV(0.5,0.5,1E9)", True), ("=TINV(0.5,9007199254740992)", True),
             ("=T.INV(0.5,1048576)", True), ("=T.INV(1E-100,1E3)", True), ("=BETA.INV(1E-100,1E3,1E-3)", True),
             ("=SEQUENCE(1000,1001)", False), ("=T.INV(0.001,1E3)", False),
             ("=SEQUENCE(1048576,4096)", False), ("?", False))
    problems = [f"{formula}: listed={not want}" for formula, want in cases if gap(hang(formula), "control") != want]
    for kind in ("panic", "crash (exit 134)"):
        if gap({"fn": "T.INV", "formula": "=T.INV(1E-308,2)", "kind": kind, "detail": "control"}, "control"):
            problems.append(f"=T.INV(1E-308,2): a {kind} at an absurd probability is listed")
    for problem in problems:
        print(f"control native gap FAILED: {problem}", flush=True)
    print(f"M9 fuzz native gap controls {'OK' if not problems else 'FAILED'}", flush=True)
    return not problems


def large(fatal):
    """A case killed past the per-call bound, re-run alone (tests/m9/large_results.py: the same
    bound, or the large-result hang ceiling): True when it passes there."""
    if fatal.get("kind") != "hang" or fatal.get("case") is None or fatal.get("formula") in (None, "?"):
        return False
    import large_results
    outcome = large_results.regrade(fatal["formula"], fuzz_wasm.session_shape(), "native")
    if outcome[0] == "fail":
        fatal["detail"] = f"{fatal.get('detail', '')}; {outcome[2]}"
        return False
    return True


def sweep(registry, work):
    failures, exercised, start, skip, runs, cases = [], set(), 0, [], 0, 0
    t = time.time()
    while True:
        runs += 1
        progress = work / f"sweep-{runs}.json"
        code, stdout, stderr = run(["candidate", "--phase", "sweep", "--start", str(start), "--skip", ",".join(skip)],
                                   timeout=1800, progress=progress)
        failures += tagged(stdout, "M9-FAIL")
        plan = tagged(stdout, "M9-SWEEP-PLAN")
        summary = tagged(stdout, "M9-SWEEP")
        if summary:
            exercised |= set(summary[0]["exercised"])
            cases += summary[0]["cases"]
            if code not in (0, 1):
                print(f"M9 fuzz sweep: unexpected exit {code} after the summary")
                failures.append({"fn": "?", "formula": "?", "kind": f"exit {code}", "detail": stderr[-400:]})
            break
        fatal = tagged(stdout, "M9-FATAL")
        fatal = fatal[0] if fatal else unreported(code, stderr, progress)
        cleared = large(fatal) or gap(fatal, "sweep")
        if not cleared:
            failures.append(fatal)
        if fatal.get("case") is None:
            print(f"M9 fuzz sweep: unattributed death {fatal}")
            break
        if plan:
            per_fn = plan[0]["per_fn"]
            ran = registry[start // per_fn:fatal["case"] // per_fn + 1]
            exercised |= {name for name in ran if name not in skip}
        exercised.add(fatal["fn"])
        cases += fatal["case"] - start + 1
        start, skip = fatal["case"] + 1, skip + ([] if cleared else [fatal["fn"]])
    failures = [f for f in failures if not gap(f, "sweep")]
    by_fn = {}
    for f in failures:
        by_fn.setdefault(f["fn"], []).append(f)
    print(f"M9 fuzz sweep: {len(exercised)} of {len(registry)} registry names exercised, {cases} cases, "
          f"{runs} process(es), {time.time() - t:.1f}s")
    for name in sorted(by_fn):
        fs = by_fn[name]
        kinds = sorted({f["kind"] for f in fs})
        print(f"  FAIL {name}: {len(fs)} case(s) {kinds}; e.g. {fs[0]['formula']} -> {fs[0]['kind']} {fs[0]['detail']}")
    ok = exercised == set(registry)
    if not ok:
        print(f"M9 fuzz sweep: names not exercised: {sorted(set(registry) - exercised)[:20]}")
    return by_fn, ok


def dims(work):
    """The dimension cases (array constructors across the wasm32 usize wrap and the sheet
    and array-size limits), resumed after each fatal case."""
    failures, start, runs, cases = [], 0, 0, 0
    t = time.time()
    while True:
        runs += 1
        progress = work / f"dims-{runs}.json"
        code, stdout, stderr = run(["candidate", "--phase", "dims", "--start", str(start)], timeout=1800,
                                   progress=progress)
        failures += tagged(stdout, "M9-FAIL")
        summary = tagged(stdout, "M9-DIMS")
        if summary:
            cases += summary[0]["cases"]
            if code not in (0, 1):
                failures.append({"fn": "?", "formula": "?", "kind": f"exit {code}", "detail": stderr[-400:]})
            break
        fatal = tagged(stdout, "M9-FATAL")
        fatal = fatal[0] if fatal else unreported(code, stderr, progress)
        if not (large(fatal) or gap(fatal, "dims")):
            failures.append(fatal)
        if fatal.get("case") is None:
            print(f"M9 fuzz dims: unattributed death {fatal}")
            break
        cases += fatal["case"] - start + 1
        start = fatal["case"] + 1
    failures = [f for f in failures if not gap(f, "dims")]
    for f in failures:
        print(f"  FAIL dims {f['fn']}: {f['formula']} -> {f['kind']} {f['detail']}")
    print(f"M9 fuzz dims: {cases} cases, {runs} process(es), {len(failures)} failure(s), {time.time() - t:.1f}s")
    return failures


def random(seed, cases, seconds, jobs, work):
    t = time.time()
    procs = []
    for j in range(jobs):
        args = ["candidate", "--phase", "random", "--seed", str(seed + 7919 * j), "--cases", str(-(-cases // jobs))]
        if seconds:
            args += ["--seconds", str(seconds), "--cases", str(1 << 62)]
        progress = work / f"random-{j}.json"
        env = dict(os.environ, M9_FUZZ_AS_BYTES=str(AS_BYTES), M9_FUZZ_BOUND_MS=str(BOUND_MS),
                   M9_FUZZ_PROGRESS=str(progress))
        procs.append((progress, subprocess.Popen([BINARY, *args], env=env, preexec_fn=limit, text=True,
                                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)))
    failures, total = [], 0
    for progress, p in procs:
        try:
            stdout, stderr = p.communicate(timeout=(seconds or 0) + 3600)
            code = p.returncode
        except subprocess.TimeoutExpired:
            p.kill()
            stdout, stderr = p.communicate()
            code = "timeout"
        summary = tagged(stdout, "M9-RANDOM")
        fail = tagged(stdout, "M9-FAIL") + tagged(stdout, "M9-FATAL")
        if summary:
            total += summary[0]["cases"]
            refused = sum(summary[0]["refused"].values())
            print(f"M9 fuzz random job seed {summary[0]['seed']}: {summary[0]['cases']} cases, "
                  f"{summary[0]['evaluated']} evaluated, {refused} refused, {summary[0]['seconds']:.1f}s")
        else:
            if not fail:
                fail = [unreported(code, stderr, progress)]
            total += (fail[0].get("case") or 0) + 1
        failures += fail
    failures = [f for f in failures if not large(f) and not gap(f, "random")]
    for f in failures:
        print(f"  FAIL random {f['fn']}: {f['formula']} -> {f['kind']} {f['detail']}")
    print(f"M9 fuzz random: {total} cases in {jobs} job(s), {len(failures)} failure(s), {time.time() - t:.1f}s")
    return failures


def candidate(long, cases, jobs):
    registry = json.loads(subprocess.run([BINARY, "registry"], capture_output=True, text=True, check=True).stdout)
    assert len(registry) == len(set(registry)) == 497, len(registry)
    seed = int(os.environ.get("M9_SEED", "9009"))
    seconds = int(os.environ["M9_FUZZ_SECONDS"]) if long and os.environ.get("M9_FUZZ_SECONDS") else 0
    if long and not seconds:
        cases *= 20
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        by_fn, covered = sweep(registry, work)
        dim = dims(work)
        rand = random(seed, cases, seconds, jobs, work)
    count = len(by_fn) + len(dim) + len(rand) + (0 if covered else 1)
    print(f"M9 fuzz candidate: {count} failures ({len(by_fn)} failing functions in the sweep, "
          f"{len(dim)} dimension cases, {len(rand)} in the random phase, seed {seed})")
    if by_fn:
        print("M9 fuzz failing functions: " + " ".join(sorted(by_fn)))
    return count == 0


def main():
    args = sys.argv[1:]
    mode = next((a for a in args if a in ("controls", "candidate", "wasm", "all")), "all")
    long = "--m9-fuzz" in args
    def opt(name, default):
        return int(args[args.index(name) + 1]) if name in args else default
    cases = opt("--cases", int(os.environ.get("M9_FUZZ_CASES", "150000")))
    mem = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    jobs = opt("--jobs", max(1, min(os.cpu_count() or 1, 4, (mem - (2 << 30)) // AS_BYTES)))
    if "--no-build" not in args:
        build()
    ok = True
    if mode in ("controls", "all"):
        ok = controls(jobs) and ok
    if mode in ("candidate", "all"):
        ok = candidate(long, cases, jobs) and ok
    if mode in ("wasm", "all"):
        seed = int(os.environ.get("M9_SEED", "9009"))
        wasm_random = opt("--wasm-random", int(os.environ.get("M9_FUZZ_WASM_RANDOM", "3000")))
        per_fn = opt("--wasm-per-fn", 0 if long else int(os.environ.get("M9_FUZZ_WASM_PER_FN", "84")))
        ok = fuzz_wasm.candidate(seed, per_fn, wasm_random * (20 if long else 1), jobs) and ok
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
