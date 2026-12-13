#!/usr/bin/env python3
"""Freeze M5 truth first; then compare installed native and wasm tiers against it."""

import argparse
import contextlib
import json
import os
import subprocess
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path

import f2
from corpus import fixed, generated
from depth_sweep import case as depth_case
from rules import HERE, build_stock
from workbooks import check_replay, journal_history, rand_chain

ROOT = HERE.parents[2]
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
TIERS = ("tier0_calc", "tier1_table", "tier2_finance", "tier3_full")


def build(crate, profile="debug", features=None):
    args = ["cargo", "build", "--manifest-path", HERE / crate / "Cargo.toml"]
    if crate == "property":
        args.append("--locked")
    if profile == "release":
        args.append("--release")
    if features:
        args.extend(["--no-default-features", "--features", features])
    subprocess.run(args, env={**os.environ, "CARGO_TARGET_DIR": str(TARGET)}, check=True)
    return TARGET / profile / ("m5-cycle-" + crate)


@contextlib.contextmanager
def pipe(cmd):
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         encoding="utf-8", bufsize=1)
    try:
        yield p
    finally:
        p.stdin.close()
        p.stdout.close()
        if p.poll() is None:
            p.terminate()
        p.wait()


def proptest(exe, seed, count, test):
    with pipe([exe, str(seed), str(count)]) as proc:
        for line in proc.stdout:
            sample = json.loads(line)
            try:
                test(sample)
                outcome = "ok"
            except AssertionError as exc:
                outcome = "fail: " + str(exc).replace("\n", " ")[:2500]
            proc.stdin.write(outcome + "\n")
            proc.stdin.flush()
        if proc.wait():
            raise AssertionError(f"cycle property failed; replay M5_SEED={seed}")


def score(case, result, native):
    diffs = result["diffs"]
    assert len(diffs) == len(case.request["batches"]), "missing batch result"
    committed = 0
    for i, diff in enumerate(diffs):
        if i in case.errors:
            assert "FormulaNestingExceeded" in diff.get("Err", ""), f"batch {i+1}: {str(diff)[:160]}"
        else:
            committed += 1
            assert diff.get("Ok", {}).get("tx_id") == committed, f"batch {i+1}: {str(diff)[:160]}"
    cells = {(c["sheet_id"], c["row"], c["col"]): c["value"] for c in result["cells"]}
    assert len(cells) == len(result["cells"]), "duplicate cell"
    for a in sorted(cells.keys() | case.values.keys()):
        got, want = cells.get(a, ["blank"]), case.values.get(a, ["blank"])
        assert got == want, f"cell {a}: got {got}, want {want}"
    if native:
        have = sorted((f for f in result["integrity"] if f["kind"] == "CircularReference"),
                      key=lambda f: f["cells"])
        want = [dict(kind="CircularReference", cells=[list(a) for a in group])
                for group in case.groups]
        assert have == want, f"static integrity groups {have} != {want}"


def compare(case, targets):
    for name, tier, native, proc in targets:
        if case.tier > tier or (case.request.get("names") and not native):
            continue
        proc.stdin.write(json.dumps(case.request, separators=(",", ":")) + "\n")
        proc.stdin.flush()
        reply = proc.stdout.readline()
        if not reply:
            raise RuntimeError(f"{name}: trap/EOF in {case.label}")
        try:
            score(case, json.loads(reply), native)
        except (KeyError, TypeError, ValueError, AssertionError) as exc:
            raise AssertionError(f"{case.label}: {name}: {exc}") from exc


def controls_on_comparison(cases):
    from copy import deepcopy
    from rules import addr, num
    case = next(c for c in cases if c.label == "retarget/tx1")
    model = dict(diffs=[dict(Ok=dict(tx_id=1))], integrity=[],
                 cells=[dict(sheet_id=s, row=r, col=c, value=v)
                        for (s, r, c), v in case.values.items()])
    score(case, model, True)
    for a, wrong in ((addr("B1"), num(42)), (addr("G1"), ["error", "#CIRC!"]), (None, None)):
        bad = deepcopy(model)
        if a is None:
            bad["integrity"].append(dict(kind="CircularReference", cells=[list(addr("A1"))]))
        else:
            for c in bad["cells"]:
                if (c["sheet_id"], c["row"], c["col"]) == a:
                    c["value"] = wrong
        try:
            score(case, bad, True)
        except AssertionError:
            continue
        raise AssertionError(f"comparator accepted a dynamic-cycle mutation at {a}")
    # The superseded M5 static rule (pin every static SCC member) must fail every F2
    # checkpoint that has a dormant SCC: that is the fork's current answer.
    for case in cases:
        if not case.label.startswith("F2/"):
            continue
        dormant = [a for g in case.groups for a in g if case.values.get(a) != ["error", "#CIRC!"]]
        if not dormant:
            continue
        static = deepcopy(model)
        static["cells"] = [dict(sheet_id=s, row=r, col=c,
                                value=["error", "#CIRC!"] if (s, r, c) in dormant else v)
                           for (s, r, c), v in case.values.items()]
        static["diffs"] = [dict(Ok=dict(tx_id=i + 1)) for i in range(len(case.request["batches"]))]
        static["integrity"] = [dict(kind="CircularReference", cells=[list(a) for a in g])
                               for g in case.groups]
        try:
            score(case, static, True)
        except AssertionError:
            continue
        raise AssertionError(f"comparator accepted the superseded static pin in {case.label}")


def main():
    if not __debug__:
        raise RuntimeError("cycle verification requires Python assertions")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--oracle-only", action="store_true")
    p.add_argument("--deep", action="store_true")
    p.add_argument("--seed", type=int, default=int(os.environ.get("M5_SEED", "51333")))
    args = p.parse_args()
    if not 0 <= args.seed < 2**64:
        p.error("--seed must fit u64")
    cases = 512 if args.deep else 64
    stock = build_stock("debug", "oracle")
    driver = build("property")
    journals = list(journal_history(stock))
    f2_cases, f2_journals = f2.cases(stock)
    controls = [*fixed(stock), *journals, *rand_chain(stock), *f2_cases, depth_case(stock)]
    controls_on_comparison(controls)

    @lru_cache(maxsize=None)
    def freeze_sample(key):
        return tuple(generated(stock, json.loads(key)))

    proptest(driver, args.seed, cases, lambda s: freeze_sample(json.dumps(s)))
    print(f"M5 cycle referee OK: {len(controls)} fixed checkpoints ({len(f2_cases)} CHIS-85 F2); "
          f"{cases} proptest graphs × 4 tier variants × 3 switch states, seed={args.seed}; "
          f"executed-read pins and cut-oracle truth frozen", flush=True)
    if args.oracle_only:
        return
    subprocess.run(["cargo", "build", "--manifest-path", ROOT / "crates/diff-harness/m5/tier-peer/Cargo.toml",
                    "--features", "tier3_full", "--target-dir", TARGET], check=True)
    check_replay(TARGET / "debug/m5-tier-peer", journals)
    for history in f2_journals:
        check_replay(TARGET / "debug/m5-tier-peer", history, sheets=([1, "Sheet1"],))
    with ExitStack() as stack:
        targets = []
        for profile in ("debug", "release"):
            exe = build("native", profile, "engine-core/tier3_full")
            targets.append((f"native/{profile}", 3, True, stack.enter_context(pipe([exe]))))
        for tier, name in enumerate(TIERS):
            wasm = TARGET / "m5/wasm" / f"{name}.wasm"
            targets.append((f"wasm/{name}", tier, False,
                            stack.enter_context(pipe(["node", HERE / "wasm.mjs", wasm]))))
        for c in controls:
            compare(c, targets)
        def check_sample(sample):
            for case in freeze_sample(json.dumps(sample)):
                compare(case, targets)
        proptest(driver, args.seed, cases, check_sample)
    print(f"M5 cycle differential OK: debug + release native, four wasm tiers, seed={args.seed}")


if __name__ == "__main__":
    main()
