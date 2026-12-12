#!/usr/bin/env python3
"""M9 §7: the amended M5 cycle rule (CHIS-85 F2, David 2026-12-12).

Only loops that a calculation actually runs are #CIRC!; dormant selector arms and
metadata reads stay M3 integrity findings and compute, as in Excel.

  --oracle-only   freeze the amended M5 cycle referee (executed-read pins for every
                  reference, F2 fixtures and journals, proptest graphs, comparator
                  controls including the superseded static pin) and the depth-sweep
                  truth. Builds no candidate.
  (default)       then grade the candidates: the M5 cycle differential (native debug and
                  release, four WASM tiers, SQLite restore/replay of every journal), the
                  depth sweep (9 evaluator budgets x 4/16 MiB threads x debug/release),
                  and every F2 checkpoint through the M9 production session (native
                  release m8-native and tier3_xlsx.wasm on Node).

The expected pins are computed by the Python referee alone, so the same expectations
grade x86_64 and AArch64 hosts.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CYCLES = ROOT / "tests/m5/cycles"
sys.path.insert(0, str(CYCLES))
sys.path.insert(0, str(ROOT / "tests/m8"))


def step(name, *args):
    print(f"==> M9 cycles: {name}", flush=True)
    return subprocess.run([sys.executable, "-B", *map(str, args)], cwd=ROOT).returncode


def a1(address):
    _, row, col = address
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(65 + rem) + letters
    return f"{letters}{row}"


def session_checkpoints(stock):
    """(label, [edit batches as A1 dicts], expected {A1: value}) for every F2 checkpoint."""
    import f2
    cases, _ = f2.cases(stock)
    out = []
    for case in cases:
        batches = []
        for b in case.request["batches"]:
            assert all(o["op"] == "set" and o["sheet_id"] == 1 for o in b["ops"]), case.label
            batches.append({a1((1, o["row"], o["col"])): o["input"] for o in b["ops"]})
        assert all(a[0] == 1 for a in case.values), case.label
        out.append((case.label, batches, {a1(a): v for a, v in case.values.items()}, case.values))
    return out


def grade_sessions(checkpoints):
    from hosts import DEFAULTS, Peer
    module = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
    failures = []
    for kind in ("native", "node"):
        wrong = 0
        with tempfile.TemporaryDirectory() as tmp, Peer(kind, Path(tmp) / kind, module) as peer:
            for label, batches, expected, by_address in checkpoints:
                handle = peer.call("create", **DEFAULTS)["handle"]
                for edits in batches:
                    peer.call("apply", handle=handle, **DEFAULTS,
                              edits=[{"ref": ref, "input": raw} for ref, raw in edits.items()])
                # The expected cells plus two rows and columns past them: every other cell is blank.
                rows = max(r for _, r, _ in by_address) + 2
                cols = max(c for _, _, c in by_address) + 2
                box = f"A1:{a1((1, rows, cols))}"
                got = peer.call("read", handle=handle, ref=box, limit=10000, formulas=False)["values"]
                diffs = []
                for r, line in enumerate(got, 1):
                    for c, value in enumerate(line, 1):
                        want = by_address.get((1, r, c), ["blank"])
                        if value != want:
                            diffs.append(f"{a1((1, r, c))} got {value} want {want}")
                if diffs:
                    wrong += 1
                    failures.append(f"{kind} {label}: {len(diffs)} wrong, first: {'; '.join(diffs[:3])}")
        print(f"F2 session {kind}: {len(checkpoints) - wrong}/{len(checkpoints)} checkpoints match Excel",
              flush=True)
    return failures


def main():
    if not __debug__:
        raise RuntimeError("M9 cycles requires Python assertions")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--oracle-only", action="store_true")
    p.add_argument("--seed", type=int,
                   default=int(os.environ.get("M9_SEED", os.environ.get("M5_SEED", "51333"))))
    args = p.parse_args()
    seed = ["--seed", str(args.seed)]
    referee = [CYCLES / "run.py", *seed]
    depth = [CYCLES / "depth_sweep.py"]
    if args.oracle_only:
        codes = [step("amended M5 cycle referee (oracle)", *referee, "--oracle-only"),
                 step("depth-sweep truth (oracle)", *depth, "--oracle-only")]
        from rules import build_stock
        checkpoints = session_checkpoints(build_stock("debug", "oracle"))
        print(f"M9 cycles oracle: {len(checkpoints)} F2 session checkpoints frozen", flush=True)
        if any(codes):
            raise SystemExit(f"M9 cycles oracle exit codes: referee={codes[0]} depth={codes[1]}")
        print("M9 cycles controls OK (executed-read referee, F2 Excel values, superseded static pin rejected)")
        return
    from rules import build_stock
    checkpoints = session_checkpoints(build_stock("debug", "oracle"))
    m5 = step("M5 cycle differential (native debug+release, WASM tiers, restore/replay)", *referee)
    sweep = step("depth sweep (budgets x thread stacks x debug/release)", *depth)
    failures = grade_sessions(checkpoints)
    for line in failures:
        print("  " + line)
    session = int(bool(failures))
    print(f"M9 cycles candidate exit codes: m5_cycles={m5} depth={sweep} session={session}", flush=True)
    if m5 or sweep or session:
        raise SystemExit(1)
    print("M9 cycles OK")


if __name__ == "__main__":
    main()
