#!/usr/bin/env python3
"""Compare values to pinned IronCalc in the *same* unmodified Cargo profile.

Quick repro: python3 -B scripts/m2-stack-audit.py --profile release --minimal
Add --raw to test plain Model::evaluate on the fork with hooks disabled and enabled.
No max-depth, stack-limit, codegen, or runtime stack overrides.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "crates/diff-harness/m2"
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
sys.path.insert(0, str(ROOT / "tests/m2"))
sys.dont_write_bytecode = True

from gate import indexed, request, wire
from redteam.cycle_histories import batch, generated, put
from redteam.regressions import ROUND2


def cycle(name, formulas):
    ops = [put((1, row, 1), "=" + raw) for row, raw in enumerate(formulas, 1)]
    return dict(name=name, cells=[], batches=[batch(*ops)])


def cases(minimal):
    yield cycle("three-cell-cycle", ["-" * 142 + "A2+A3", "A1", "ISERROR(A1)"])
    if not minimal:
        prefix = [f"ABS(IFERROR(A{row + 1},0))" for row in range(1, 55)]
        yield cycle("abs-iferror-chain", [*prefix, "A56+A57", "A55", "ISERROR(A55)"])
        for seed, indices in ROUND2.items():
            for index in indices:
                yield generated(seed, index)


def build(profile, role):
    if role.startswith("raw-"):
        manifest = ROOT / "tests/m2/stack_audit/Cargo.toml"
        binary = "m2-stack-full"
    else:
        manifest = SUITE / role / "Cargo.toml"
        binary = f"m2-{role}"
    cmd = ["cargo", "build", "--manifest-path", str(manifest)]
    if profile == "release":
        cmd.append("--release")
    if role == "raw-on":
        cmd.extend(["--features", "chiselkit"])
    subprocess.run(cmd, check=True, env={**os.environ, "CARGO_TARGET_DIR": str(TARGET)})
    return TARGET / profile / binary


def states(executable, case, oracle):
    result = subprocess.run([executable], input=packet(case, oracle),
                            text=True, stdout=subprocess.PIPE, check=True)
    snapshots = [json.loads(s)["state"] for s in result.stdout.splitlines()]
    if len(snapshots) != len(case["batches"]):
        raise ValueError(f"{executable}: wrong snapshot count for {case['name']}")
    return snapshots


def packet(case, oracle):
    lines = [case["cells"], *(request(b, oracle) for b in case["batches"])]
    return "".join(wire(line) + "\n" for line in lines)


def mismatch(expected, actual):
    for tx, (want, got) in enumerate(zip(expected, actual, strict=True), 1):
        if want == got:
            continue
        if want["sheets"] != got["sheets"]:
            return f"tx {tx} sheets: oracle={want['sheets']} actual={got['sheets']}"
        a, b = indexed(want), indexed(got)
        for addr in sorted(a.keys() | b.keys()):
            if a.get(addr) != b.get(addr):
                return f"tx {tx} cell {addr}: oracle={a.get(addr)} actual={b.get(addr)}"
        raise ValueError(f"tx {tx}: unclassified state difference")
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["debug", "release", "both"], default="both")
    parser.add_argument("--minimal", action="store_true", help="only the three-cell cycle")
    parser.add_argument("--emit-minimal", action="store_true", help="print its adapter input and exit")
    parser.add_argument("--raw", action="store_true", help="include feature-off/on full-pass controls")
    args = parser.parse_args()
    if args.emit_minimal:
        print(packet(next(cases(True)), True), end="")
        return False
    suite = list(cases(args.minimal))
    profiles = ["debug", "release"] if args.profile == "both" else [args.profile]
    oracles = {}
    for p in profiles:
        binary = build(p, "oracle")
        oracles[p] = [states(binary, case, True) for case in suite]
        print(f"{p} oracle: {len(suite)} histories, {sum(map(len, oracles[p]))} snapshots", flush=True)
    failures = 0
    for p in profiles:
        for role in (["raw-off", "raw-on", "candidate"] if args.raw else ["candidate"]):
            binary = build(p, role)
            errors = 0
            for case, expected in zip(suite, oracles[p], strict=True):
                diff = mismatch(expected, states(binary, case, role != "candidate"))
                if diff:
                    print(f"FAIL {p} {role} {case['name']}: {diff}", flush=True)
                    errors += 1
            print(f"{p} {role}: {len(suite) - errors}/{len(suite)} histories match", flush=True)
            failures += errors
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
