"""M9 Excel deviation register gate (tests/m9/excel_deviations.toml).

    python3 -B tests/m9/register_check.py --oracle-only   # schema, pristine, cut wiring, controls
    python3 -B tests/m9/register_check.py                 # oracle phase, then the candidate phase
    python3 -B tests/m9/register_check.py --record        # measure pristine and fill the TOML

A listed formula (exact match after trimming) must answer its Excel value, and every
other populated cell must still equal pristine IronCalc. The reference for "every other
cell" is pristine IronCalc with the oracle-side cut (crates/diff-harness/register.rs):
the listed cell holds its Excel literal and pristine grades everything downstream.

Every evaluation that may trap, hang or allocate runs in its own process with a wall
clock bound and RLIMIT_AS. The candidate is the production session API: the native
m8-native peer and target/m5/wasm/tier3_xlsx.wasm on Node (tests/m8/node.mjs), both
built by tests/m9/build.py.
"""

import argparse
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "tests/m5/wasm"))
import register  # noqa: E402
import build  # noqa: E402

AS_LIMIT = 4 << 30
TIMEOUT = 10.0
ALONE = 30.0
TIMED_OUT = ("hang", "slow")
MOCK = HERE / "fuzz_mock.mjs"
BOUND = {"native": 2.0, "wasm": 5.0}
TARGETS = ("native", "wasm")
BLANK = ["blank"]
DRIVER = ROOT / "crates/diff-harness/m9/Cargo.toml"
DRIVER_TARGET = ROOT / "target/m9"
NATIVE_DRIVER = DRIVER_TARGET / "release/m9-pristine"
GLUE = DRIVER_TARGET / "js/m9_pristine.js"
M8_NATIVE = ROOT / "target/release/m8-native"
MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
REF = re.compile(r"([A-Z]+)([0-9]+)")
WORKERS = max(1, min(4, os.cpu_count() or 1))


def limit():
    os.setsid()
    resource.setrlimit(resource.RLIMIT_AS, (AS_LIMIT, AS_LIMIT))


def isolated(argv, stdin, timeout=TIMEOUT):
    """('ok', stdout) | ('trap', detail) | ('hang', detail) for one bounded process."""
    try:
        proc = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout,
                              preexec_fn=limit, cwd=ROOT)
    except subprocess.TimeoutExpired:
        return "hang", f"no answer within {timeout:g} s"
    if proc.returncode == 0:
        return "ok", proc.stdout
    tail = " ".join(proc.stderr.split())[-240:]
    native_trap = proc.returncode < 0 or "panicked" in proc.stderr or "memory allocation" in proc.stderr
    wasm_trap = "RuntimeError" in proc.stderr
    if native_trap or wasm_trap:
        return "trap", f"exit {proc.returncode}: {tail}"
    raise RuntimeError(f"harness failure in {argv[0]} (exit {proc.returncode}): {tail}")


# ---------------------------------------------------------------- pristine drivers

def build_drivers():
    build.cmd("cargo", "build", "--quiet", "--locked", "--release", "--manifest-path", DRIVER,
              "--target-dir", DRIVER_TARGET)
    build.cmd("cargo", "build", "--quiet", "--locked", "--release", "--target", build.TARGET,
              "--manifest-path", DRIVER, "--target-dir", DRIVER_TARGET)
    assert build.output("wasm-bindgen", "--version").strip() == "wasm-bindgen 0.2.129"
    build.cmd("wasm-bindgen", "--target", "web", "--out-dir", GLUE.parent,
              DRIVER_TARGET / build.TARGET / "release/m9_pristine.wasm")
    (GLUE.parent / "package.json").write_text('{"type":"module"}\n')


def inputs_of(entry):
    """Ordered Sheet1 edits: context cells first, then the listed formula in A1."""
    return [*sorted(entry["cells"].items(), key=lambda kv: address(kv[0])), ("A1", entry["formula"])]


def address(ref):
    m = REF.fullmatch(ref)
    col = 0
    for ch in m[1]:
        col = col * 26 + ord(ch) - 64
    return int(m[2]), col


def ref_name(row, col):
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{row}"


def pristine(target, cells, cut, timeout=TIMEOUT):
    """Pristine IronCalc on one target: ('ok', {ref: value}) | ('trap', ...) | ('hang', ...)."""
    argv = [NATIVE_DRIVER] if target == "native" else ["node", HERE / "pristine.mjs", GLUE]
    kind, out = isolated(argv, json.dumps({"cut": cut, "cells": [list(c) for c in cells]}), timeout)
    return (kind, json.loads(out)["cells"]) if kind == "ok" else (kind, out)


def outcome(result):
    kind, cells = result
    return cells.get("A1", BLANK) if kind == "ok" else kind


# ---------------------------------------------------------------- grading

def grade(inputs, reference, candidate):
    """Failures of one candidate book against the cut reference (empty list = pass).

    A cell whose input is a listed formula accepts its excel or excel_also values;
    every other populated cell (context, spills, dependents) must equal pristine.
    """
    kind, cells = candidate
    if kind != "ok":
        return [f"{kind}: {cells}"]
    listed = {ref: accepted(text) for ref, text in inputs if accepted(text)}
    failures = []
    for ref in sorted(set(reference) | set(cells), key=address):
        got = cells.get(ref, BLANK)
        if ref in listed:
            if got not in listed[ref]:
                failures.append(f"{ref} = {got}, Excel {listed[ref][0]}"
                                + (f" (or {listed[ref][1:]})" if len(listed[ref]) > 1 else ""))
        elif got != reference.get(ref, BLANK):
            failures.append(f"{ref} = {got}, pristine {reference.get(ref, BLANK)}")
    return failures


BY_FORMULA = {}


def accepted(text):
    entry = BY_FORMULA.get(text.strip())
    return [entry["excel"], *entry.get("excel_also", [])] if entry else None


# ---------------------------------------------------------------- oracle phase

def measure(entries):
    """Raw pristine (no cut) and cut references for every entry on both targets.

    A measurement that hangs in the parallel pass where a hang does not match the record (a cut
    reference, or a recorded value) is re-run alone once the pass is over, under the 30 s
    ceiling: under load the 10 s clock can cut off a value pristine computes in 3 s."""
    jobs = [(e, t, cut) for e in entries for t in TARGETS for cut in (False, True)]
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda j: pristine(j[1], inputs_of(j[0]), j[2]), jobs))
    for i, (e, t, cut) in enumerate(jobs):
        if results[i][0] == "hang" and (cut or not register.abnormal(register.pristine_for(e, t))):
            results[i] = pristine(t, inputs_of(e), cut, timeout=ALONE)
            print(f"  ALONE pristine {t} {e['id']}{' (cut)' if cut else ''}: hang in the parallel pass, "
                  f"alone {outcome(results[i])}", flush=True)
    table = {}
    for (e, t, cut), r in zip(jobs, results):
        table[e["id"], t, cut] = r
    return table


def check_pristine(entries, table):
    failures = []
    for e in entries:
        for t in TARGETS:
            measured = outcome(table[e["id"], t, False])
            if not register.same_pristine(register.pristine_for(e, t), measured):
                failures.append(f"{e['id']}: recorded {t} pristine {register.pristine_for(e, t)}, measured {measured}")
            kind, ref = table[e["id"], t, True]
            if kind != "ok":
                failures.append(f"{e['id']}: cut reference {t} {kind}: {ref}")
            elif ref.get("A1") != e["excel"]:
                failures.append(f"{e['id']}: oracle literal {e['excel']} round-trips to {ref.get('A1')} on {t}")
        if table[e["id"], "native", True] != table[e["id"], "wasm", True]:
            failures.append(f"{e['id']}: cut references differ across targets")
    return failures


def reference(table, e):
    return table[e["id"], "native", True][1]


def controls(entries, table):
    failures = []

    def expect(ok, message):
        if not ok:
            failures.append(message)

    # (a) listed but not implemented: pristine itself as the candidate fails every entry (on
    # each target where its recorded pristine differs from Excel). Every entry deviates on at
    # least one target of at least one architecture (register.validate); an entry whose
    # pristine is CPU-dependent may already meet Excel on every target of this host.
    flagged, deviating = set(), set()
    for t in TARGETS:
        for e in entries:
            deviates = register.pristine_for(e, t) not in [e["excel"], *e.get("excel_also", [])]
            caught = bool(grade(inputs_of(e), reference(table, e), table[e["id"], t, False]))
            expect(caught == deviates, f"(a) pristine {t} as candidate: {e['id']} flagged={caught}")
            if caught:
                flagged.add(e["id"])
            if deviates:
                deviating.add(e["id"])
    per_arch = {e["id"] for e in entries
                if any(isinstance(e.get(f"pristine_{t}"), dict) for t in TARGETS)}
    expect(flagged == deviating and {e["id"] for e in entries} - deviating <= per_arch,
           f"(a) never reported as not implemented: {sorted(deviating - flagged)}; "
           f"meets Excel on this host: {sorted({e['id'] for e in entries} - deviating)}")
    # (c) a candidate meeting Excel passes; one value outside excel/excel_also fails.
    for e in entries:
        ref = reference(table, e)
        for value in [e["excel"], *e.get("excel_also", [])]:
            expect(not grade(inputs_of(e), ref, ("ok", {**ref, "A1": value})),
                   f"(c) {e['id']}: accepted value {value} is refused")
        wrong = ["error", "#N/A"] if e["excel"] != ["error", "#N/A"] else ["error", "#REF!"]
        expect(grade(inputs_of(e), ref, ("ok", {**ref, "A1": wrong})),
               f"(c) {e['id']}: {wrong} outside excel/excel_also passes")
        for c in e["cells"]:
            expect(grade(inputs_of(e), ref, ("ok", {**ref, c: ["text", "moved"]})),
                   f"(c) {e['id']}: a changed context cell {c} passes")
        expect(grade(inputs_of(e), ref, ("ok", {**ref, "Z99": ["number", "3ff0000000000000"]})),
               f"(c) {e['id']}: an extra spilled cell passes")
    # A trap and a hang are one recorded class ("fails abnormally"); a value matches only itself.
    one, two = ["number", "3ff0000000000000"], ["number", "4000000000000000"]
    for recorded, measured, same in (("trap", "hang", True), ("hang", "trap", True), ("hang", "hang", True),
                                     (one, one, True), (one, "hang", False), (one, "trap", False),
                                     ("hang", one, False), ("trap", one, False), (one, two, False)):
        expect(register.same_pristine(recorded, measured) == same,
               f"(d) recorded {recorded} vs measured {measured}: same={not same}")
    # (b) parity: an unlisted deviation fails, even next to listed ones and on a near-miss formula.
    near = "=ISERROR(ACOS({3}))"
    assert accepted(near) is None
    cases = [[("A1", "=1+1"), ("B1", "=A1*2")], [("A1", near)]]
    for e in entries[:3] + entries[-3:]:
        cases.append([*inputs_of(e), ("D9", "=A1"), ("E9", "=ISERROR(A1)")])
    refs = [pristine("native", c, True) for c in cases]
    expect(all(kind == "ok" for kind, _ in refs), "(b) cut references of the parity cases failed")
    refs = [r for _, r in refs]
    honest = [grade(c, r, ("ok", dict(r))) for c, r in zip(cases, refs)]
    expect(not any(honest), f"(b) an exact candidate fails parity: {honest}")
    two = {**refs[0], "A1": ["number", "4008000000000000"], "B1": ["number", "4018000000000000"]}
    expect(grade(cases[0], refs[0], ("ok", two)), "(b) unlisted =1+1 answering 3 passes parity")
    expect(grade(cases[1], refs[1], ("ok", {**refs[1], "A1": ["boolean", True]})),
           f"(b) unlisted near-miss {near} answering TRUE passes parity")
    expect(refs[1]["A1"] == ["boolean", False], f"(b) pristine {near} = {refs[1]['A1']}")
    for c, r in zip(cases[2:], refs[2:]):
        expect(r["D9"] == r["A1"], f"(b) dependent of a cut cell is not graded downstream: {r}")
        expect(grade(c, r, ("ok", {**r, "D9": ["error", "#CALC!"]})),
               "(b) a wrong dependent of a listed cell passes parity")
    return failures


def cut_wiring(entries):
    """Every listed formula reaches the M2, M5 native and M5 WASM oracles as its Excel value."""
    failures = []
    requests = [{"batches": [{"clock_ms": 0, "seed": 0, "ops": [
        {"op": "set", "sheet_id": 1, "row": address(r)[0], "col": address(r)[1], "input": text}
        for r, text in inputs_of(e)]}]} for e in entries]
    jsonl = "".join(json.dumps(q) + "\n" for q in requests)
    referee = ROOT / "target/m5-referee/release/m5-referee"
    build.cmd("cargo", "build", "--quiet", "--locked", "--release", "--manifest-path",
              ROOT / "crates/diff-harness/m5/referee/Cargo.toml", "--target-dir", referee.parents[1])
    peers = {"M5 native referee": [referee, "oracle"],
             "M5 pristine WASM": ["node", ROOT / "tests/m5/wasm/oracle.mjs", build.oracle(), "--jsonl"]}
    for name, argv in peers.items():
        kind, out = isolated(argv, jsonl, timeout=120)
        if kind != "ok":
            failures.append(f"{name}: {kind} {out}")
            continue
        for e, line in zip(entries, out.splitlines(), strict=True):
            got = {ref_name(c["row"], c["col"]): c["value"] for c in json.loads(line)["cells"]}
            if got.get("A1") != e["excel"]:
                failures.append(f"{name} {e['id']}: A1 = {got.get('A1')}, Excel {e['excel']}")
    m2 = ROOT / "crates/diff-harness/m2"
    for crate in ("oracle", "seeded-oracle"):
        build.cmd("cargo", "build", "--quiet", "--manifest-path", m2 / crate / "Cargo.toml",
                  env={**os.environ, "CARGO_TARGET_DIR": str(ROOT / "target")})
        binary = ROOT / "target/debug" / f"m2-{crate}"
        for e, q in zip(entries, requests):
            record = {"clock_ms": 0, "seed": 0, "ops": q["batches"][0]["ops"]}
            kind, out = isolated([binary], "[]\n" + json.dumps(record) + "\n", timeout=60)
            if kind != "ok":
                failures.append(f"M2 {crate} {e['id']}: {kind} {out}")
                continue
            result = json.loads(out)
            cells = {(r, c): (raw, v) for _, r, c, raw, v in result["state"]["cells"]}
            if cells.get((1, 1)) != (e["formula"], e["excel"]) or [1, 1, 1] not in result["formulas"]:
                failures.append(f"M2 {crate} {e['id']}: A1 = {cells.get((1, 1))}, formulas {result['formulas']}")
    return failures


def oracle_phase(entries):
    t0 = time.monotonic()
    build_drivers()
    table = measure(entries)
    failures = check_pristine(entries, table)
    failures += controls(entries, table)
    failures += cut_wiring(entries)
    failures += timing_controls()
    for f in failures:
        print(f"ORACLE FAIL {f}", flush=True)
    traps = sum(outcome(table[e["id"], "native", False]) == "trap" for e in entries)
    hangs = sum(outcome(table[e["id"], "native", False]) == "hang" for e in entries)
    print(f"M9 register oracle: {len(entries)} entries, pristine native {traps} traps / {hangs} hangs, "
          f"recorded pristine matches native and WASM (trap/hang as one class), controls (a)(b)(c)(d), "
          f"the re-run-alone timing controls and the M2/M5 cut wiring "
          f"{'FAILED' if failures else 'OK'} in {time.monotonic() - t0:.0f} s", flush=True)
    return table, failures


# ---------------------------------------------------------------- candidate phase

class Host:
    def __init__(self, target, argv=None):
        self.target = target
        argv = argv or ([M8_NATIVE] if target == "native" else ["node", ROOT / "tests/m8/node.mjs", MODULE])
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, preexec_fn=limit, cwd=ROOT)

    def call(self, request):
        self.proc.stdin.write(json.dumps({"request": json.dumps(request), "file": []}) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise EOFError(self.proc.stderr.read())
        return json.loads(line)["result"]


def session(target, entry, reference, argv=None):
    """One entry on one candidate host, in its own process: ('ok', cells) or a failure kind.

    The whole process has the 10 s wall clock (a host that never answers is a hang); the
    entry's apply, after a warm-up book, must also answer within the per-call bound."""
    host = Host(target, argv)
    timer = threading.Timer(TIMEOUT, host.proc.kill)
    timer.start()
    try:
        warm = host.call({"op": "create", "clock_ms": "0", "seed": "1"})["ok"]["handle"]
        host.call({"op": "apply", "handle": warm, "clock_ms": "0", "seed": "1",
                   "edits": [{"ref": "A1", "input": "=SUM(SEQUENCE(9))"}]})
        host.call({"op": "close", "handle": warm})
        handle = host.call({"op": "create", "clock_ms": "0", "seed": "1"})["ok"]["handle"]
        edits = [{"ref": r, "input": text} for r, text in inputs_of(entry)]
        t0 = time.monotonic()
        applied = host.call({"op": "apply", "handle": handle, "clock_ms": "0", "seed": "1", "edits": edits})
        took = time.monotonic() - t0
        if "ok" not in applied:
            return "refused", applied
        if took > BOUND[target]:
            return "slow", f"apply took {took:.2f} s > {BOUND[target]:g} s"
        rows = max([address(r)[0] for r in reference] + [1]) + 2
        cols = max([address(r)[1] for r in reference] + [1]) + 2
        read = host.call({"op": "read", "handle": handle, "ref": f"A1:{ref_name(rows, cols)}",
                          "limit": 10000, "formulas": False})
        if "ok" not in read:
            return "refused", read
        cells = {}
        for r, row in enumerate(read["ok"]["values"], 1):
            for c, v in enumerate(row, 1):
                if v != BLANK:
                    cells[ref_name(r, c)] = v
        return "ok", cells
    except EOFError as died:
        if not timer.is_alive():
            return "hang", f"no answer within {TIMEOUT:g} s"
        return "trap", " ".join(str(died).split())[-240:]
    finally:
        timer.cancel()
        if host.proc.poll() is None:
            host.proc.kill()
        host.proc.wait()


def settle(jobs, results, run, label):
    """Re-run alone, once the parallel pass is over, every job that ran past its time bound
    ('hang' or 'slow'), with the same bounds; the second outcome stands. A loaded runner can
    push a 0.4 s call past 2 s in the parallel pass; a true hang or a slow call fails alone too."""
    results = list(results)
    for i, job in enumerate(jobs):
        if results[i][0] in TIMED_OUT:
            first = results[i]
            results[i] = run(job)
            print(f"  ALONE {label(job)}: {first[0]} in the parallel pass ({str(first[1])[:80]}), "
                  f"alone {results[i][0]}", flush=True)
    return results


def timing_controls():
    """The re-run alone keeps the bounds: a host that never answers and one answering after the
    bound fail on their re-run too, and a host slow only on its first run passes."""
    e = {"id": "timing-control", "formula": "=SEQUENCE(1000,1001)", "cells": {}}
    ref = {"A1": ["number", "3ff0000000000000"]}
    failures = []
    with tempfile.TemporaryDirectory() as work:
        hosts = {"hang": ["node", MOCK, "hang", e["formula"]],
                 "slow": ["node", MOCK, "slow", e["formula"], str(int(BOUND["native"] * 1000) + 1500)],
                 "slow-once": ["node", MOCK, "slow-once", e["formula"], str(Path(work) / "ran")]}
        jobs = list(hosts)
        run = lambda name: session("native", e, ref, hosts[name])
        got = dict(zip(jobs, settle(jobs, [run(name) for name in jobs], run, lambda name: f"control {name}")))
    for name, want in (("hang", "hang"), ("slow", "slow"), ("slow-once", "ok")):
        if got[name][0] != want:
            failures.append(f"timing control {name}: {got[name][0]} after the re-run alone, expected {want}")
    return failures


def candidate_phase(entries, table, targets):
    t0 = time.monotonic()
    for path in [M8_NATIVE] * ("native" in targets) + [MODULE] * ("wasm" in targets):
        if not path.is_file():
            raise SystemExit(f"candidate missing: {path.relative_to(ROOT)} (run python3 -B tests/m9/build.py)")
    jobs = [(e, t) for e in entries for t in targets]
    run = lambda j: session(j[1], j[0], reference(table, j[0]))
    with ThreadPoolExecutor(WORKERS) as pool:
        results = settle(jobs, pool.map(run, jobs), run, lambda j: f"{j[1]} {j[0]['id']}")
    failing = {}
    for (e, t), result in zip(jobs, results):
        problems = grade(inputs_of(e), reference(table, e), result)
        if problems:
            failing.setdefault(e["id"], []).append(t)
            print(f"FAIL {t} {e['id']} [{e['class']}] {e['formula']}: {'; '.join(problems)[:300]}", flush=True)
    print(f"M9 register candidate: {len(failing)}/{len(entries)} entries not implemented "
          f"({', '.join(targets)}; {time.monotonic() - t0:.0f} s)", flush=True)
    return failing


# ---------------------------------------------------------------- record

def record(entries, table):
    """Fill pristine = "TBD" lines of the TOML from the measured raw pristine outcomes."""
    text = register.TOML.read_text(encoding="utf-8")
    blocks = text.split("\n[[deviation]]\n")
    by_id = {e["id"]: e for e in entries}
    for i, block in enumerate(blocks[1:], 1):
        ident = re.search(r'^id = "([^"]+)"$', block, re.M)[1]
        native, wasm = (outcome(table[ident, t, False]) for t in TARGETS)
        line = (f"pristine = {json.dumps(native, ensure_ascii=False)}" if native == wasm else
                f"pristine = \"split\"\npristine_native = {json.dumps(native, ensure_ascii=False)}\n"
                f"pristine_wasm = {json.dumps(wasm, ensure_ascii=False)}")
        blocks[i] = re.sub(r'^pristine = "TBD"$', lambda _: line, block, count=1, flags=re.M)
        assert ident in by_id
    register.TOML.write_text("\n[[deviation]]\n".join(blocks), encoding="utf-8")
    meets = [e["id"] for e in entries for t in TARGETS
             if outcome(table[e["id"], t, False]) in [e["excel"], *e.get("excel_also", [])]]
    print(f"recorded pristine for {len(entries)} entries; pristine already meets Excel: {sorted(set(meets))}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--target", choices=("native", "wasm", "both"), default="both")
    parser.add_argument("--only", metavar="PREFIX", help="grade only the entries whose id starts with PREFIX "
                        "(the M9b gate runs its xlookup-computed- entries this way)")
    args = parser.parse_args()
    if shutil.which("wasm-bindgen") is None:
        tools = Path.home() / ".cache/sheet-m5-tools/bin"
        os.environ["PATH"] = f"{os.environ['PATH']}:{tools}"
    doc, entries = register.load(allow_tbd=args.record)
    if not args.record:
        register.check_json(doc)
        register.selftest(doc)
    print(f"M9 register schema OK: {len(entries)} deviations"
          f"{'' if args.record else ', JSON sibling in sync, schema controls refused'}", flush=True)
    for e in entries:
        e.setdefault("cells", {})
        BY_FORMULA[e["formula"]] = e
    if args.only:
        entries = [e for e in entries if e["id"].startswith(args.only)]
        if not entries:
            raise SystemExit(f"no register entry id starts with {args.only!r}")
    if args.record:
        build_drivers()
        record(entries, measure(entries))
        return 0
    table, failures = oracle_phase(entries)
    if failures:
        return 1
    if args.oracle_only:
        return 0
    targets = TARGETS if args.target == "both" else (args.target,)
    return 1 if candidate_phase(entries, table, targets) else 0


if __name__ == "__main__":
    sys.exit(main())
