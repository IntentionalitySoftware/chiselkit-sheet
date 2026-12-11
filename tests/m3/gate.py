"""Run and freeze the pristine-oracle phase before building the M3 candidate."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import secrets
import subprocess
from tempfile import TemporaryDirectory

from claims import exact_difference
from integrity import assert_campaign, assert_silent_tamper, expected_flags, integrity_cases, tamper_fixture
from lineage import Referee, check_lineage_controls, lineage_cases, proof


ROOT = Path(__file__).resolve().parents[2]
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
FIXTURES = ROOT / "tests/fixtures"
BUDGET_NS = 1_000_000


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def build(profile, role):
    args = ["cargo", "build", "--manifest-path", ROOT / f"crates/diff-harness/m3/{role}/Cargo.toml"]
    if profile == "release":
        args.append("--release")
    subprocess.run(args, check=True, env={**os.environ, "CARGO_TARGET_DIR": str(TARGET)})
    return TARGET / profile / f"m3-{role}"


def run(exe, scenario, *args):
    result = subprocess.run([exe, *args], input=wire(scenario), text=True, encoding="utf-8",
                            stdout=subprocess.PIPE, check=True)
    rows = [json.loads(line) for line in result.stdout.removesuffix("\n").split("\n")]
    check(len(rows) == len(scenario["steps"]), f"{exe}: incomplete response")
    return rows


def alias_cases(rng, n):
    for k in range(n):
        row = rng.randrange(2, 20000)
        id_ = rng.randrange(3, 1 << 32)
        chosen = rng.randrange(1, 26)
        c0, c1 = chr(64 + chosen), chr(65 + chosen)
        magnitude = str(rng.randrange(1, 1000))
        left, right = [id_, row, chosen], [id_, row, chosen + 1]
        selector, lookup, root = [1, row, 1], [1, row, 2], [1, row, 3]
        cases = [
            [left + [magnitude], right + [magnitude], selector + [f"Data!{c0}{row}"],
             lookup + [f"=INDIRECT(A{row})"], root + [f"=B{row}+B{row}"]],
            [selector + [f"Data!{c1}{row}"]],
            [right + [magnitude], left + [""], right + [magnitude]],
        ]
        yield f"equal-retarget-{k}", {
            "sheets": [[1, "Sheet1"], [id_, "Data"]], "names": [],
            "steps": [{"cells": cells, "targets": [root, lookup, left, right]} for cells in cases],
        }


def clean_scenario(f):
    return {"sheets": f["sheets"], "names": f["names"],
            "steps": [{"cells": f["cells"], "targets": f["targets"]}]}


def sampled_targets(f, snap, rng, deep):
    formulas, literals = [], []
    for *addr, raw, _, formula in snap["cells"]:
        if raw is not None:
            (formulas if formula else literals).append(tuple(addr))
    n = 2 if deep else 1
    targets = {tuple(p) for p in f["targets"]}
    targets.update(rng.sample(formulas, 384 * n))
    targets.update(rng.sample(literals, 128 * n))
    targets = sorted(targets)
    rng.shuffle(targets)
    return [list(p) for p in targets]


def fixture_case(path, exe, rng, deep):
    f = json.loads(path.read_bytes())
    ids = {p[0] for p in f["sheets"]}
    addresses = {tuple(p[:3]) for p in f["cells"]}
    check(len(ids) >= 2 and len(addresses) == len(f["cells"]) >= 10_000,
          f"{path.name}: fixture size / duplicate address")
    s = clean_scenario(f)
    clean, = run(exe, s)
    errors = [(p[:3], p[4]) for p in clean["cells"] if p[4][0] == "error"]
    check(not errors, f"{path.name}: clean model contains errors: {errors[:3]}")
    tamper, injected = tamper_fixture(f, clean, rng.getrandbits(64))
    s["steps"][0]["targets"] = sampled_targets(f, clean, rng, deep)
    s["steps"].append(tamper)
    return s, injected


def prepare(profile, out, fixtures, seed, deep, bench_only):
    print(f"==> M3 {profile} oracle and structural referee (seed={seed})", flush=True)
    exe = build(profile, "oracle")
    rng = random.Random(seed)
    cases = [] if bench_only else [
        *lineage_cases(), *integrity_cases(), *alias_cases(rng, 64 if deep else 6)]
    names = set()
    queue = []

    def stage(name, scenario, labels=None):
        check(name not in names, f"duplicate case {name}")
        names.add(name)
        snapshots = run(exe, scenario)
        flags = expected_flags(scenario, snapshots)
        check_lineage_controls(name, scenario, snapshots)
        if labels is not None:
            check(flags == [[], labels], f"{name} clean/tamper truth: {flags} != {[[], labels]}")
            assert_silent_tamper(snapshots[0], snapshots[1], labels)
        elif name in campaign_names:
            assert_campaign(name, flags)
        expected, last_tx = [], {}
        for i, (step, snap, fs) in enumerate(zip(scenario["steps"], snapshots, flags, strict=True), 1):
            for *cell, _ in step["cells"]:
                last_tx[tuple(cell)] = i
            ref = Referee(scenario, snap)
            ps = []
            for addr in step["targets"]:
                canonical = wire(proof(ref, addr, last_tx))
                ps.append(canonical if labels is None else hashlib.sha256(canonical.encode()).hexdigest())
            expected.append({"proofs": ps, "flags": wire(fs)})
        subdir = out / str(len(queue))
        subdir.mkdir()
        (subdir / "input.json").write_text(wire(scenario), encoding="utf-8")
        (subdir / "expected.json").write_text(wire(expected), encoding="utf-8")
        queue.append((name, subdir, labels is not None))

    campaign_names = {name for name, _ in integrity_cases()}
    for name, scenario in cases:
        stage(name, scenario)
    for path in fixtures:
        scenario, labels = fixture_case(path, exe, rng, deep)
        stage(path.stem, scenario, labels)
        print(f"  {path.stem}: clean=0, injections={len(labels)}, "
              f"sample={len(scenario['steps'][0]['targets'])}", flush=True)
    print(f"M3 {profile} oracle OK: {len(queue)} histories, {len(fixtures)} locked models", flush=True)
    return queue


def differences(name, scenario, actual, expected):
    for i, (row, truth) in enumerate(zip(actual, expected, strict=True)):
        if row["flags"] != truth["flags"]:
            yield f"{name} tx {i+1} flags: {row['flags'][:600]} != {truth['flags'][:600]}"
        for j, (got, want) in enumerate(zip(row["proofs"], truth["proofs"], strict=True)):
            if error := exact_difference(got, want):
                target = scenario["steps"][i]["targets"][j]
                yield f"{name} tx {i+1} {target}: {error}"


def p99_ns(samples):
    return sorted(samples)[math.ceil(0.99 * len(samples)) - 1]


def check_candidate(profile, queue, exe=None):
    if exe is None:
        exe = build(profile, "candidate")
    errors = []
    for name, directory, fixture in queue:
        s = json.loads((directory / "input.json").read_bytes())
        expected = json.loads((directory / "expected.json").read_bytes())
        args = ["fixture"] if fixture else ["record", directory / "journal.sqlite"]
        actual = run(exe, s, *args)
        errors.extend(differences(name, s, actual, expected))
        if not fixture:
            replay = {**s, "steps": [{**step, "cells": []} for step in s["steps"]]}
            errors.extend(differences(f"{name} replay", s, run(exe, replay, "replay", args[1]), expected))
        elif profile == "release":
            ns = actual[0]["ns"]
            check(len(ns) == len(s["steps"][0]["targets"]) >= 512, f"{name}: sample count")
            check(all(isinstance(t, int) and t >= 0 for t in ns), f"{name}: invalid timing")
            percentile = p99_ns(ns)
            print(f"M3 bench {name}: n={len(ns)} p99={percentile / 1e6:.6f} ms "
                  f"max={max(ns) / 1e6:.6f} ms", flush=True)
            if percentile >= BUDGET_NS:
                errors.append(f"{name}: p99 {percentile} ns must be < {BUDGET_NS}")
    check(not errors, "\n".join(errors))
    print(f"M3 {profile} OK: {len(queue)} histories", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", nargs="+", choices=["debug", "release"], default=["debug", "release"])
    p.add_argument("--bench", action="store_true", help="release-only: run locked models, omit microcases")
    p.add_argument("--oracle-only", action="store_true", help="develop/check the referee without a candidate")
    args = p.parse_args()
    fixtures = sorted(FIXTURES.glob("*.json"))
    check(len(fixtures) == 10, "must have exactly ten locked JSON workbooks")
    subprocess.run(["python3", "-B", ROOT / "scripts/generate-m3-fixtures.py", "--check"], check=True)
    locked = {}
    for line in (FIXTURES / "SHA256SUMS").read_text().splitlines():
        digest, file = line.split()
        locked[Path(file).name] = digest
    check(locked == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in fixtures},
          "fixture manifest disagrees with committed bytes")
    seed = int(os.environ.get("M3_SEED", os.environ.get("M2_SEED", str(secrets.randbits(62)))))
    deep = os.environ.get("M3_DEEP") == "1"
    profiles = ["release"] if args.bench else args.profile
    with TemporaryDirectory(prefix="chisel-m3-") as temp:
        queues = {}
        for profile in profiles:
            out = Path(temp, profile)
            out.mkdir()
            queues[profile] = prepare(profile, out, fixtures, seed, deep, args.bench)
        if not args.oracle_only:
            errors = []
            for profile in profiles:
                try:
                    check_candidate(profile, queues[profile])
                except AssertionError as e:
                    errors.append(f"{profile}: {e}")
            check(not errors, "\n".join(errors))


if __name__ == "__main__":
    main()
