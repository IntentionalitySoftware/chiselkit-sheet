"""M9 fuzz gate, WASM leg (docs/contracts/m9.md section 1, "Fuzz gate").

The cases come from crates/diff-harness/m9/fuzz (`m9-fuzz cases`), so they are the
native gate's own generator output: a seeded per-function sample of the deterministic
sweep, every dimension case (array constructors sized across the wasm32 usize wrap)
and seeded random formulas. Each case runs on two session hosts in the same order:
the production WASM (target/m5/wasm/tier3_xlsx.wasm on Node, tests/m9/fuzz_host.mjs: the
tests/m8/node.mjs protocol, responses written through unparsed) and
the native peer (target/release/m8-native). Both use the native gate's session shape
(`m9-fuzz session`: context cells, A1, the reads of A:CV and 1:1).

Checks per case: the WASM host neither dies (a trap, an abort, an allocation refused
by the 4 GiB address-space limit) nor runs past its bound (5 s, the apply and the
reads), and no response holds a non-finite number or NaN/inf text. The native host
gets the same checks with its 2 s bound. A case past its bound is re-run alone on a fresh
host once every worker has finished (tests/m9/large_results.py): under the same bound, or
under the 30 s hang ceiling when its result has 250,000 to 1,000,000 cells.
Cross-target: when both answer, WASM's outcome (A1's value, or the refusal code of the
apply) equals native's bit for bit, except that numbers within 2 ulps are listed as drift
(David 2026-12-13: 1-ulp drift is accepted). Otherwise a disagreement fails when pristine
IronCalc (tests/m9/register_check.py drivers, the same context and formula) agrees across
targets; when pristine splits too and each candidate target equals its own pristine target
bit for bit, the case is listed (libm last bits, or a wasm32 cast at 2^32 and beyond). A
failure whose formula needs absurd arguments (absurd(): 1E15 or more, or a dimension or count
of 1E6 or more other than ROWS(A:A)'s 1,048,576) is listed as a known gap, not gated.
Pristine's RAND/RANDBETWEEN/RANDARRAY are unseeded, so in a formula
calling one a number or text is compared with pristine by type only. A host that dies or hangs is killed and both hosts restart; the
leg resumes with the next case.
"""

import json
import os
import random
import re
import resource
import select
import struct
import subprocess
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BINARY = ROOT / "target/release/m9-fuzz"
M8_NATIVE = ROOT / "target/release/m8-native"
MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
MOCK = ROOT / "tests/m9/fuzz_mock.mjs"
CANDIDATE = {"native": [str(M8_NATIVE)], "wasm": ["node", str(ROOT / "tests/m9/fuzz_host.mjs"), str(MODULE)]}
BOUND = {"native": 2.0, "wasm": 5.0}
TARGETS = ("native", "wasm")
STARTUP = 60.0
AS_BYTES = int(os.environ.get("M9_FUZZ_AS_GIB", "4")) << 30
TRIGGER = "=SEQUENCE(1048576,4096)"
AGREE = "=SEQUENCE(1000,1001)"
SPLIT = "=MUNIT(4294967296)"
LIBM = "=SECH(1)"
RANDOM = re.compile(r"\bRAND(BETWEEN|ARRAY)?\(")


def limit():
    os.setsid()
    resource.setrlimit(resource.RLIMIT_AS, (AS_BYTES, AS_BYTES))


class Hang(Exception):
    pass


class Died(Exception):
    pass


def scan(v):
    """First non-finite number or NaN/inf text anywhere in a response (as check.rs scan)."""
    if isinstance(v, list):
        if len(v) == 2 and v[0] == "number" and isinstance(v[1], str):
            try:
                bits = int(v[1], 16)
            except ValueError:
                bits = None
            if bits is None or len(v[1]) != 16:
                return "protocol", f"bad number encoding {v[1]!r}"
            if bits >> 52 & 0x7FF == 0x7FF:
                return "non-finite", f"number {v[1]}"
            return None
        if len(v) == 2 and v[0] == "text" and isinstance(v[1], str):
            s = v[1]
            return ("nan-text", f"text {s!r}") if "NaN" in s or "inf" in s or "Infinity" in s else None
        for x in v:
            found = scan(x)
            if found:
                return found
    elif isinstance(v, dict):
        for x in v.values():
            found = scan(x)
            if found:
                return found
    return None


def judge(responses):
    """('value', A1) | ('refused', code) | ('fail', kind, detail), as check.rs run_case."""
    for i, response in enumerate(responses):
        found = scan(response)
        if found:
            return ("fail", *found)
        if "error" in response:
            if i == 0:
                return "refused", response["error"]
            return "fail", "protocol", f"read refused: {json.dumps(response)[:200]}"
        if "ok" not in response:
            return "fail", "protocol", f"bad response: {json.dumps(response)[:200]}"
    values = responses[1]["ok"].get("values") or [[]]
    return "value", (values[0][0] if values[0] else ["blank"])


class Host:
    """One session host process under RLIMIT_AS; calls carry a wall-clock deadline."""

    def __init__(self, argv, session):
        self.session = session
        self.err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.err,
                                     preexec_fn=limit, cwd=ROOT)
        self.buf = b""
        self.slack = 0.0
        self.handle = None
        self.uses = 0
        deadline = time.monotonic() + STARTUP
        self.eval("=SUM(SEQUENCE(9))", deadline)
        self.close_book(deadline)

    def call(self, request, deadline):
        try:
            self.proc.stdin.write((json.dumps({"request": json.dumps(request), "file": []}) + "\n").encode())
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            raise Died(self.stderr()) from None
        fd = self.proc.stdout.fileno()
        chunks = [self.buf]
        while b"\n" not in chunks[-1]:
            remaining = deadline + self.slack - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise Hang()
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                raise Died(self.stderr())
            chunks.append(chunk)
        started = time.monotonic()
        line, _, self.buf = b"".join(chunks).partition(b"\n")
        result = json.loads(line)["result"]
        self.slack += time.monotonic() - started
        return result

    def stderr(self):
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.err.seek(0)
        lines = [line.strip() for line in self.err.read().decode(errors="replace").splitlines() if line.strip()]
        keys = ("Error", "panicked", "abort", "bad_alloc", "memory allocation")
        line = next((line for line in lines if any(k in line for k in keys)), lines[-1] if lines else "")
        return f"exit {self.proc.returncode}: {line[:300]}"

    def close_book(self, deadline):
        if self.handle is not None:
            closed = self.call({"op": "close", "handle": self.handle}, deadline)
            assert "ok" in closed, closed
            self.handle = None

    def book(self, deadline):
        if self.uses >= self.session["cases_per_book"]:
            self.close_book(deadline)
        if self.handle is None:
            created = self.call({"op": "create", "clock_ms": "0", "seed": "1"}, deadline)
            self.handle = created["ok"]["handle"]
            edits = [{"ref": r, "input": text} for r, text in self.session["context"]]
            applied = self.call({"op": "apply", "handle": self.handle, "clock_ms": "0", "seed": "1",
                                 "edits": edits}, deadline)
            assert "ok" in applied, applied
            self.uses = 0
        self.uses += 1
        return self.handle

    def eval(self, formula, deadline):
        """The case's session calls; the bound excludes the harness's own JSON decoding."""
        self.slack = 0.0
        handle = self.book(deadline)
        applied = self.call({"op": "apply", "handle": handle, "clock_ms": "0", "seed": "1",
                             "edits": [{"ref": "A1", "input": formula}]}, deadline)
        if "ok" not in applied:
            return [applied]
        out = [applied]
        limit_cells = self.session["limit"]
        for whole, bounded in self.session["reads"]:
            read = self.call({"op": "read", "handle": handle, "ref": whole, "limit": limit_cells,
                              "formulas": False}, deadline)
            if read.get("error") == "ReadLimitExceeded":
                read = self.call({"op": "read", "handle": handle, "ref": bounded, "limit": limit_cells,
                                  "formulas": False}, deadline)
            out.append(read)
        return out

    def kill(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, 9)
        self.proc.wait()
        for f in (self.proc.stdin, self.proc.stdout, self.err):
            try:
                f.close()
            except OSError:
                pass


def run_case(hosts, argv, session, target, formula):
    """One case on one target; the host is replaced after a death or a hang."""
    if hosts.get(target) is None:
        hosts[target] = Host(argv[target], session)
    deadline = time.monotonic() + BOUND[target]
    try:
        return judge(hosts[target].eval(formula, deadline))
    except Hang:
        hosts[target].kill()
        hosts[target] = None
        return "fail", "hang", f"no answer within {BOUND[target]:g} s"
    except Died as died:
        hosts[target].kill()
        hosts[target] = None
        return "fail", "trap", str(died)


def worker(cases, argv, session, results):
    hosts = {}
    try:
        for case in cases:
            outcome = {t: run_case(hosts, argv, session, t, case["formula"]) for t in TARGETS}
            if any(hosts.get(t) is None for t in TARGETS):
                for t in TARGETS:
                    if hosts.get(t) is not None:
                        hosts[t].kill()
                        hosts[t] = None
            results.append((case, outcome))
    finally:
        for host in hosts.values():
            if host is not None:
                host.kill()


def pristine_rc():
    """tests/m9/register_check.py with its pristine drivers built (once; the register step
    of verify-m9.sh normally built them already)."""
    import register_check
    if not (register_check.NATIVE_DRIVER.is_file() and register_check.GLUE.is_file()):
        register_check.build_drivers()
    return register_check


def pinned(formula, value):
    """Pristine draws RAND, RANDBETWEEN and RANDARRAY from an unseeded generator, so in a
    formula that calls one, a number or text compares by its type only (errors stay exact)."""
    if isinstance(value, list) and value[:1] in (["number"], ["text"]) and RANDOM.search(formula.upper()):
        return [value[0], "(random)"]
    return value


def pristine_outcomes(formulas, session, jobs):
    """Pristine IronCalc's A1 per target for each formula: a value, or 'trap' / 'hang'."""
    rc = pristine_rc()
    jobs_list = [(f, t) for f in formulas for t in TARGETS]
    with ThreadPoolExecutor(jobs) as pool:
        found = list(pool.map(lambda j: rc.outcome(rc.pristine(j[1], [*session["context"], ("A1", j[0])], False)),
                              jobs_list))
    return {job: value for job, value in zip(jobs_list, found)}


# David 2026-12-13 (CREW.md): failures that need absurd arguments are listed as known gaps, not
# gated: a number of 1E15 or more, or a dimension or count of 1E6 or more other than 1,048,576
# (ROWS(A:A), which plausible whole-column formulas such as SEQUENCE(ROWS(A:A),4096) produce).
LITERAL = re.compile(r"(?<![A-Za-z_$0-9.])[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")
SHEET_ROWS = 1_048_576


# Noggin 2026-12-13: an inverse distribution's shape or degrees-of-freedom parameter of 1E6 or
# more is not a realistic model input either, 1,048,576 included (BETAINV(0.5,0.5,1E9) hangs
# pristine and the fork). The probability, location, scale and bounds arguments are not shape.
# Noggin 2026-12-13: a probability argument to an inverse distribution strictly between 0 and
# 1E-15, or between 1-1E-15 and 1, is not a realistic input either (BETAINV(1E-100,1E3,1E-3)
# hangs pristine and the fork; T.INV(1E-100,2) is inaccurate in both and splits across targets).
# This class lists hangs, mismatches and non-finite values only: a trap there stays gated, as a
# crash loses the workbook (the register's T.INV/BETA.INV/F.INV entries at 1E-308 and 1E-300).
# 0, 1 and out-of-range probabilities stay realistic (a mistyped argument must answer #NUM!).
PROBABILITY_ARGS = {"T.INV": 0, "T.INV.2T": 0, "TINV": 0, "CHISQ.INV": 0, "CHISQ.INV.RT": 0, "CHIINV": 0,
                    "F.INV": 0, "F.INV.RT": 0, "FINV": 0, "BETA.INV": 0, "BETAINV": 0, "GAMMA.INV": 0,
                    "GAMMAINV": 0, "NORM.INV": 0, "NORMINV": 0, "NORM.S.INV": 0, "NORMSINV": 0,
                    "LOGNORM.INV": 0, "LOGINV": 0, "BINOM.INV": 2, "CRITBINOM": 2}
TRAP_KINDS = ("trap", "panic", "crash", "alloc", "abort")
SHAPE_ARGS = {"T.INV": (1,), "T.INV.2T": (1,), "TINV": (1,), "CHISQ.INV": (1,), "CHISQ.INV.RT": (1,),
              "CHIINV": (1,), "F.INV": (1, 2), "F.INV.RT": (1, 2), "FINV": (1, 2), "BETA.INV": (1, 2),
              "BETAINV": (1, 2), "GAMMA.INV": (1,), "GAMMAINV": (1,)}
CALL = re.compile(r"(?<![A-Za-z_.0-9])(" + "|".join(sorted(map(re.escape, {**SHAPE_ARGS, **PROBABILITY_ARGS}),
                                                         key=len, reverse=True)) + r")\(", re.I)


def call_args(formula, open_paren):
    """The top-level argument texts of the call whose '(' is at open_paren."""
    args, depth, quoted, begin = [], 0, False, open_paren + 1
    for i in range(open_paren, len(formula)):
        ch = formula[i]
        if ch == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
            if depth == 0:
                args.append(formula[begin:i])
                return args
        elif ch == "," and depth == 1:
            args.append(formula[begin:i])
            begin = i + 1
    return args


def literal_arg(args, k):
    text = args[k].strip().lstrip("+") if k < len(args) else ""
    return float(text) if LITERAL.fullmatch(text) else None


def absurd_shape(formula, probability):
    for m in CALL.finditer(formula):
        name, args = m[1].upper(), call_args(formula, m.end() - 1)
        if any((x := literal_arg(args, k)) is not None and x >= 1e6 for k in SHAPE_ARGS.get(name, ())):
            return True
        if probability and name in PROBABILITY_ARGS:
            p = literal_arg(args, PROBABILITY_ARGS[name])
            if p is not None and (0 < p < 1e-15 or 1 - 1e-15 < p < 1):
                return True
    return False


def absurd(formula, kind=None):
    """Whether a failure of `kind` on `formula` needs absurd arguments (listed as a gap)."""
    for text in LITERAL.findall(formula):
        x = float(text)
        if x >= 1e15 or (x >= 1e6 and x != SHEET_ROWS):
            return True
    return absurd_shape(formula, probability=not any(k in (kind or "") for k in TRAP_KINDS))


def grade(results, session, jobs):
    """Gated failures, and the listed rows (not failing), each tagged:
    - a trap, hang, non-finite number or NaN/inf text on either target fails;
    - drift: the targets' numbers differ by at most 2 ulps (libm last bits, accepted);
    - otherwise a disagreement fails when pristine agrees across targets; when pristine splits
      the same way and each target equals its own pristine bit for bit, the case is listed as
      libm (last bits) or cast (the wasm32 casts at 2^32 and beyond); any other value fails;
    - gap: a failure whose formula needs absurd arguments (absurd()) is listed as a known gap."""
    failures, disagree, listed = [], [], []
    for case, outcome in results:
        for t in TARGETS:
            if outcome[t][0] == "fail":
                failures.append({**case, "kind": f"{t}-{outcome[t][1]}", "detail": outcome[t][2]})
        if all(outcome[t][0] != "fail" for t in TARGETS) and outcome["native"] != outcome["wasm"]:
            if all(outcome[t][0] == "value" for t in TARGETS) and \
                    last_bits(outcome["native"][1], outcome["wasm"][1], most=2):
                listed.append({**case, "tag": "drift", "candidate": {t: outcome[t][1] for t in TARGETS}})
            else:
                disagree.append((case, outcome))
    pristine = pristine_outcomes(sorted({c["formula"] for c, _ in disagree}), session, jobs) if disagree else {}
    for case, outcome in disagree:
        p = {t: pristine[case["formula"], t] for t in TARGETS}
        got = {t: outcome[t][1] for t in TARGETS}
        row = {**case, "pristine": p, "candidate": got}
        if pinned(case["formula"], p["native"]) == pinned(case["formula"], p["wasm"]):
            failures.append({**row, "kind": "mismatch",
                             "detail": f"candidate native {json.dumps(got['native'])} wasm {json.dumps(got['wasm'])}; "
                                       f"pristine {json.dumps(p['native'])} on both"})
        elif all(outcome[t][0] == "value" and pinned(case["formula"], outcome[t][1]) == pinned(case["formula"], p[t])
                 for t in TARGETS):
            listed.append({**row, "tag": "libm" if last_bits(p["native"], p["wasm"]) else "cast"})
        else:
            failures.append({**row, "kind": "mismatch-vs-pristine",
                             "detail": f"candidate native {json.dumps(got['native'])} wasm {json.dumps(got['wasm'])}; "
                                       f"pristine native {json.dumps(p['native'])} wasm {json.dumps(p['wasm'])}"})
    gated = [f for f in failures if not absurd(f["formula"], f["kind"])]
    listed += [{**f, "tag": "gap"} for f in failures if absurd(f["formula"], f["kind"])]
    return gated, listed


NUMBER = re.compile(r"[-+]?[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")


def last_bits(a, b, most=16):
    """Pristine's own libm split (matched per target): two numbers within
    `most` ulps, or two texts identical but for numbers within `most` ulps (IMCOT)."""
    if isinstance(a, list) and isinstance(b, list) and a[:1] == b[:1] == ["number"]:
        close = ulps(a, b)
        return close is not None and close <= most
    if isinstance(a, list) and isinstance(b, list) and a[:1] == b[:1] == ["text"]:
        xs, ys = NUMBER.findall(a[1]), NUMBER.findall(b[1])
        if NUMBER.sub("#", a[1]) != NUMBER.sub("#", b[1]) or len(xs) != len(ys):
            return False
        pack = lambda s: ["number", struct.pack(">d", float(s)).hex()]
        return all(ulps(pack(x), pack(y)) is not None and ulps(pack(x), pack(y)) <= most for x, y in zip(xs, ys))
    return False


def ulps(a, b):
    """Distance in ulps between two finite numbers (None unless both are numbers)."""
    if not (isinstance(a, list) and isinstance(b, list) and a[0] == b[0] == "number"):
        return None

    def ordered(h):
        bits = int(h, 16)
        return bits if bits < 1 << 63 else (1 << 63) - bits
    return abs(ordered(a[1]) - ordered(b[1]))


def evaluate(cases, argv, session, jobs):
    """Run the cases over jobs workers (each a native and a WASM host); return per-case results."""
    shards = [cases[j::jobs] for j in range(jobs)]
    results = [[] for _ in shards]
    threads = [threading.Thread(target=worker, args=(shard, argv, session, out))
               for shard, out in zip(shards, results)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    merged = [r for out in results for r in out]
    if len(merged) != len(cases):
        raise RuntimeError(f"WASM leg harness: {len(merged)} of {len(cases)} cases ran")
    import large_results
    for case, outcome in merged:
        for t in TARGETS:
            if outcome[t][:2] == ("fail", "hang"):
                outcome[t] = large_results.regrade(case["formula"], session, t, argv)
    return merged


def generate(phase, *extra):
    out = subprocess.run([BINARY, "cases", "--phase", phase, *map(str, extra)], capture_output=True,
                         text=True, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


def session_shape():
    return json.loads(subprocess.run([BINARY, "session"], capture_output=True, text=True, check=True).stdout)


def sample_sweep(sweep, per_fn, seed):
    """A seeded sample of per_fn sweep cases from every registry function (all when per_fn is 0)."""
    if not per_fn:
        return sweep
    rng = random.Random(seed)
    by_fn = {}
    for case in sweep:
        by_fn.setdefault(case["fn"], []).append(case)
    picked = []
    for name in by_fn:
        group = by_fn[name]
        picked += sorted(rng.sample(group, min(per_fn, len(group))), key=lambda c: c["case"])
    return picked


def case_set(seed, per_fn, random_cases):
    sweep = sample_sweep(generate("sweep"), per_fn, seed)
    dims = generate("dims")
    rand = generate("random", "--seed", seed ^ 0x5741534D, "--cases", random_cases)
    return sweep, dims, rand


def report(results, session, jobs, label):
    failures, splits = grade(results, session, jobs)
    tally = Counter()
    for _, outcome in results:
        kinds = {outcome[t][0] for t in TARGETS}
        tally["evaluated" if kinds == {"value"} else "refused" if kinds == {"refused"} else "other"] += 1
    by_fn = {}
    for f in failures:
        by_fn.setdefault((f["kind"], f["fn"]), []).append(f)
    for (kind, name), fs in sorted(by_fn.items()):
        print(f"  FAIL {label} {kind} {name}: {len(fs)} case(s); e.g. [{fs[0]['phase']} {fs[0]['case']}] "
              f"{fs[0]['formula'][:160]} -> {fs[0]['detail'][:300]}", flush=True)
    for row in splits:
        c = row.get("candidate", {})
        if row["tag"] == "gap":
            what = f"{row['kind']}: {row['detail'][:200]}"
        elif row["tag"] == "drift":
            what = f"candidate native {json.dumps(c['native'])} wasm {json.dumps(c['wasm'])}"
        else:
            p = row["pristine"]
            what = (f"pristine native {json.dumps(p['native'])} wasm {json.dumps(p['wasm'])}, "
                    f"candidate native {json.dumps(c['native'])} wasm {json.dumps(c['wasm'])}")
        print(f"  LISTED {label} {row['tag']} {row['fn']} [{row['phase']} {row['case']}] {row['formula'][:160]}: {what}",
              flush=True)
    return failures, splits, tally


def candidate(seed, per_fn, random_cases, jobs):
    for path in (M8_NATIVE, MODULE, BINARY):
        if not path.is_file():
            raise SystemExit(f"M9 fuzz WASM leg: missing {path.relative_to(ROOT)} (run python3 -B tests/m9/build.py)")
    t0 = time.monotonic()
    sweep, dims, rand = case_set(seed, per_fn, random_cases)
    cases = sweep + dims + rand
    names = {c["fn"] for c in sweep}
    print(f"M9 fuzz WASM leg: {len(cases)} cases (sweep sample {len(sweep)} over {len(names)} names, "
          f"{per_fn or 'all'} per name; dims {len(dims)}; random {len(rand)}), seed {seed}, {jobs} worker(s), "
          f"bounds native {BOUND['native']:g} s / WASM {BOUND['wasm']:g} s, {AS_BYTES >> 30} GiB address space",
          flush=True)
    session = session_shape()
    results = evaluate(cases, CANDIDATE, session, jobs)
    failures, splits, tally = report(results, session, jobs, "wasm-leg")
    by_kind = Counter(f["kind"] for f in failures)
    print(f"M9 fuzz WASM leg: {len(results)} cases, {tally['evaluated']} evaluated on both, "
          f"{tally['refused']} refused on both, {len(failures)} failure(s) {dict(sorted(by_kind.items()))}, "
          f"listed (not gated) {dict(sorted(Counter(r['tag'] for r in splits).items()))}, "
          f"{time.monotonic() - t0:.1f}s", flush=True)
    return not failures


def controls(jobs):
    """The WASM leg against mock session hosts on the real case list. A real WASM trap, an
    allocation past the address-space limit, a hang past the bound, a NaN, a native trap and
    a WASM/native mismatch where pristine agrees must each fail on the trigger case only, with
    every later case still run. A native host that hangs or answers past the bound fails on its
    re-run alone too, and one slowed only on its first run (a loaded runner) passes. A 1-ulp difference is listed as drift; a wasm32 cast split that
    pristine has too (MUNIT(4294967296)) and a libm split (SECH(1)) are listed when each target
    answers its own pristine value, and a WASM value off pristine fails; a hang on an absurd
    formula is listed as a gap while the same hang on a realistic one fails. Then the
    large-result bound's controls (tests/m9/large_results.py)."""
    t0 = time.monotonic()
    sweep, dims, rand = case_set(9009, 2, 200)
    cases = sweep + dims + rand
    if not any(c["formula"] == LIBM for c in cases):
        cases.append({"fn": "SECH", "formula": LIBM, "phase": "control", "case": 0})
    session = session_shape()
    problems = []
    work = tempfile.mkdtemp()
    for trigger in (TRIGGER, AGREE, SPLIT, LIBM):
        if sum(c["formula"] == trigger for c in cases) != 1:
            problems.append(f"control trigger {trigger} is not one case of the case list")
    p = pristine_outcomes([AGREE, SPLIT, LIBM], session, jobs)
    if p[LIBM, "native"] == p[LIBM, "wasm"] or not last_bits(p[LIBM, "native"], p[LIBM, "wasm"]):
        problems.append(f"precondition: pristine has no libm last-bit split on {LIBM}: "
                        f"{p[LIBM, 'native']} / {p[LIBM, 'wasm']}")
    if p[AGREE, "native"] != p[AGREE, "wasm"] or p[AGREE, "native"] in ("trap", "hang"):
        problems.append(f"precondition: pristine splits on {AGREE}: {p[AGREE, 'native']} / {p[AGREE, 'wasm']}")
    if p[SPLIT, "native"] == p[SPLIT, "wasm"] or "trap" in (p[SPLIT, "native"], p[SPLIT, "wasm"]) \
            or "hang" in (p[SPLIT, "native"], p[SPLIT, "wasm"]):
        problems.append(f"precondition: pristine does not split on {SPLIT}: {p[SPLIT, 'native']} / {p[SPLIT, 'wasm']}")
    other = ["number", "3ff0000000000001"]
    mock = lambda fault, trigger, *value: ["node", str(MOCK), fault, trigger, *map(json.dumps, value)]
    clean = mock("none", TRIGGER)
    two = ["number", "4000000000000000"]
    plans = {
        "none": (clean, clean, [], []),
        "trap": (clean, mock("trap", TRIGGER), [("wasm-trap", TRIGGER)], []),
        "alloc": (clean, mock("alloc", TRIGGER), [("wasm-trap", TRIGGER)], []),
        "hang": (clean, mock("hang", TRIGGER), [("wasm-hang", TRIGGER)], []),
        "native-hang": (mock("hang", AGREE), clean, [("native-hang", AGREE)], []),
        "native-slow": (mock("slow", AGREE, 3500), clean, [("native-hang", AGREE)], []),
        "native-slow-once": (["node", str(MOCK), "slow-once", AGREE, str(Path(work) / "ran")], clean, [], []),
        "nan": (clean, mock("nan", TRIGGER), [("wasm-non-finite", TRIGGER)], []),
        "native-trap": (mock("trap", TRIGGER), clean, [("native-trap", TRIGGER)], []),
        "mismatch": (clean, mock("value", AGREE, two), [("mismatch", AGREE)], []),
        "drift": (clean, mock("value", AGREE, other), [], ["drift"]),
        "cast-split": (mock("value", SPLIT, p[SPLIT, "native"]), mock("value", SPLIT, p[SPLIT, "wasm"]), [], ["cast"]),
        "libm-split": (mock("value", LIBM, p[LIBM, "native"]), mock("value", LIBM, p[LIBM, "wasm"]), [], ["drift"]),
        "libm-off-pristine": (mock("value", LIBM, p[LIBM, "native"]), mock("value", LIBM, two),
                              [("mismatch-vs-pristine", LIBM)], []),
        "absurd-hang": (clean, mock("hang", SPLIT), [], ["gap"]),
    }
    for name, (native, wasm, want, want_listed) in plans.items() if not problems else ():
        (Path(work) / "ran").unlink(missing_ok=True)
        results = evaluate(cases, {"native": native, "wasm": wasm}, session, jobs)
        failures, listed = grade(results, session, jobs)
        got = [(f["kind"], f["formula"]) for f in failures]
        tags = sorted(r["tag"] for r in listed)
        refused = sum(outcome["wasm"] == ("refused", "InvalidEdit") for _, outcome in results)
        if got != want or tags != want_listed or len(results) != len(cases) or not refused:
            problems.append(f"{name}: got {got[:5]}, listed {tags}, {len(results)} of {len(cases)} cases, "
                            f"{refused} refused")
        else:
            what = f"detected {want[0][0]} on {want[0][1]}" if want else \
                f"pass, listed {want_listed}" if want_listed else "pass"
            detail = failures[0]["detail"][:140] if failures else ""
            print(f"control wasm-leg {name}: {what} over {len(cases)} cases {detail}", flush=True)
    for formula, want in ((TRIGGER, False), (SPLIT, True), ("=TAKE(2,-1E308)", True), ("=SEQUENCE(1000000)", True),
                          ("=WRAPCOLS(SEQUENCE(8),524288)", False), ("=SUM(DA1:DA9)", False),
                          ("=BETAINV(0.5,0.5,1E9)", True), ("=SKEW.P(BETAINV(0.5,0.5,1048576))", True),
                          ("=T.INV(0.5,1048576)", True), ("=F.INV(0.5,2,+1048576)", True),
                          ("=T.INV(0.5,999999)", False), ("=T.INV(1E-308,2)", True),
                          ("=NORM.INV(0.5,1048576,1)", False), ("=BETA.INV(0.5,2,3,0,1048576)", False),
                          ("=T.INV(1048576,2)", False), ("=T.INV(0.5,SEQUENCE(1048576))", False),
                          ("=T.INV(1E-100,1E3)", True), ("=BETAINV(0.9999999999999999,1E3,1E-3)", True),
                          ("=NORM.S.INV(1E-16)", True), ("=BINOM.INV(10,0.5,1E-20)", True),
                          ("=T.INV(0.001,1E3)", False), ("=T.INV(1E-15,2)", False), ("=T.INV(0,2)", False),
                          ("=T.INV(1,2)", False), ("=T.INV(-1E-100,2)", False), ("=BINOM.INV(1E-20,0.5,0.5)", False)):
        if absurd(formula) != want:
            problems.append(f"absurd({formula}) is {not want}")
    for formula, kind, want in (("=T.INV(1E-308,2)", "native-trap", False), ("=T.INV(1E-308,2)", "panic", False),
                                ("=T.INV(1E-100,1E3)", "hang", True), ("=T.INV(1E-100,2)", "mismatch", True),
                                ("=BETAINV(1E-9,1E3,1E-3)", "native-hang", False),
                                ("=BETAINV(0.5,0.5,1E9)", "wasm-trap", True)):
        if absurd(formula, kind) != want:
            problems.append(f"absurd({formula}, {kind}) is {not want}")
    for problem in problems:
        print(f"control wasm-leg FAILED: {problem}", flush=True)
    print(f"M9 fuzz WASM-leg controls {'OK' if not problems else 'FAILED'} ({time.monotonic() - t0:.1f}s)", flush=True)
    import large_results
    return large_results.controls() and not problems
