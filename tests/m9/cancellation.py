"""M9 §8: Excel's cancellation to zero on a final + or - (CHIS-85 F6, David 2026-12-12).

    python3 -B tests/m9/cancellation.py --oracle-only   # rewrite controls and oracle wiring
    python3 -B tests/m9/cancellation.py                 # oracle phase, then the candidate phase
    python3 -B tests/m9/cancellation.py --no-wiring     # as verify-m9.sh: controls again, wiring skipped

The oracle model is register.rs's cancellation_rewrite (LibreOffice approxSub/approxAdd on the
two operands of the formula's final binary + or -). Oracle phase: pristine with the rewrite gives
the Excel value of every case on native and WASM, pristine without it keeps the residue exactly
where the rule fires, the grading controls catch a candidate that keeps the residue, and a
cancelling formula that is NOT in the register reaches the M2, M3, M4 and M5 oracles as 0.
Candidate phase: the production session API (m8-native, tier3_xlsx.wasm on Node), each case in
its own bounded process. A listed cell accepts its Excel value (or excel_also, pending a real-Excel
check); every other populated cell must equal the rewritten pristine reference.
"""

import argparse
import hashlib
import json
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import register_check as rc

ROOT = rc.ROOT
ZERO = ["number", "0000000000000000"]


def num(x):
    return ["number", struct.pack(">d", x).hex()]


R17 = num(-2.7755575615628914e-17)


# (label, inputs {ref: text}, expected {ref: [excel, *excel_also]}, fires)
# `fires`: the rule changes A1 (pristine keeps a residue there); otherwise the rewrite is pristine.
CASES = [
    ("repro final subtraction", {"A1": "=0.5-0.4-0.1"}, {"A1": [ZERO]}, True),
    ("repro + spelling", {"A1": "=0.5+(-0.4)+(-0.1)"}, {"A1": [ZERO]}, True),
    ("references and a dependent", {"A1": "=B1-B2", "B1": "0.3", "B2": "=SUM(0.1,0.2)", "C1": "=A1*1E17"},
     {"A1": [ZERO], "C1": [ZERO]}, True),
    ("inside, 15th-digit regime (1+22 ulp)", {"A1": "=(1+4.8E-15)-1"},
     {"A1": [ZERO, num(4.884981308350689e-15)]}, True),
    ("inside, 2^-48 regime (8+15 ulp)", {"A1": "=(8+15*2^-49)-8"},
     {"A1": [ZERO, num(2.6645352591003757e-14)]}, True),
    ("inside, + of negative (-8-15 ulp)", {"A1": "=(-8-15*2^-49)+8"},
     {"A1": [ZERO, num(-2.6645352591003757e-14)]}, True),
    ("inside, - of negatives (-1-22 ulp)", {"A1": "=(-1-4.8E-15)-(-1)"},
     {"A1": [ZERO, num(-4.884981308350689e-15)]}, True),
    ("outside, 15th-digit regime (1+23 ulp)", {"A1": "=(1+5.2E-15)-1"},
     {"A1": [num(5.10702591327572e-15), ZERO]}, False),
    ("outside, 2^-48 regime (8+16 ulp, at the threshold)", {"A1": "=(8+16*2^-49)-8"},
     {"A1": [num(2.842170943040401e-14), ZERO]}, False),
    ("outside, + of negative (-8-16 ulp)", {"A1": "=(-8-16*2^-49)+8"},
     {"A1": [num(-2.842170943040401e-14), ZERO]}, False),
    ("representable integers never cancel", {"A1": "=(2^52+1)-2^52"},
     {"A1": [num(1.0), ZERO]}, False),
    ("not final: 1*(a-b)", {"A1": "=1*(0.5-0.4-0.1)"}, {"A1": [R17]}, False),
    ("not final: (a-b)*1", {"A1": "=(0.5-0.4-0.1)*1"}, {"A1": [R17]}, False),
    ("not final: (a-b)+0", {"A1": "=(0.5-0.4-0.1)+0"}, {"A1": [R17, ZERO]}, False),
    ("not final: -(a-b)", {"A1": "=-(0.5-0.4-0.1)"}, {"A1": [num(2.7755575615628914e-17), ZERO]}, False),
    ("not final: ABS(a-b)", {"A1": "=ABS(0.5-0.4-0.1)"}, {"A1": [num(2.7755575615628914e-17)]}, False),
    ("not final: SUM", {"A1": "=SUM(0.5,-0.4,-0.1)"}, {"A1": [R17, ZERO]}, False),
    ("not final: comparison", {"A1": "=0.5-0.4-0.1=0"}, {"A1": [["boolean", True], ["boolean", False]]}, False),
    ("not final: &", {"A1": '=0.5-0.4-0.1&""'},
     {"A1": [["text", "-2.77555756156289E-17"], ["text", "0"]]}, False),
    ("array operands stay pristine", {"A1": "=B1:B2-B3:B4", "B1": "0.3", "B2": "0.6",
                                      "B3": "=SUM(0.1,0.2)", "B4": "=SUM(0.4,0.2)"},
     {"A1": [num(-5.551115123125783e-17), ZERO], "A2": [num(-1.1102230246251565e-16), ZERO]}, False),
    ("1x1 array constant stays pristine", {"A1": "={0.3}-(0.1+0.2)"},
     {"A1": [num(-5.551115123125783e-17), ZERO]}, False),
]

# Not in the register: proves the class rewrite (not the register cut) reaches every value oracle.
WIRED = "=0.7+0.1-0.8"


def entry(inputs):
    return {"formula": inputs["A1"], "cells": {r: t for r, t in inputs.items() if r != "A1"}}


def pristine(target, inputs, rule):
    cells = rc.inputs_of(entry(inputs))
    argv = [rc.NATIVE_DRIVER] if target == "native" else ["node", rc.HERE / "pristine.mjs", rc.GLUE]
    kind, out = rc.isolated(argv, json.dumps({"cut": False, "rule": rule, "cells": [list(c) for c in cells]}))
    if kind != "ok":
        raise RuntimeError(f"pristine {target} {kind}: {out}")
    return json.loads(out)["cells"]


def grade(expected, reference, candidate):
    kind, cells = candidate
    if kind != "ok":
        return [f"{kind}: {cells}"]
    failures = []
    for ref in sorted(set(reference) | set(cells), key=rc.address):
        got = cells.get(ref, rc.BLANK)
        if ref in expected:
            if got not in expected[ref]:
                failures.append(f"{ref} = {got}, Excel {expected[ref][0]}"
                                + (f" (or {expected[ref][1:]})" if len(expected[ref]) > 1 else ""))
        elif got != reference.get(ref, rc.BLANK):
            failures.append(f"{ref} = {got}, reference {reference.get(ref, rc.BLANK)}")
    return failures


def measure():
    jobs = [(i, t, rule) for i in range(len(CASES)) for t in rc.TARGETS for rule in (False, True)]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = list(pool.map(lambda j: pristine(j[1], CASES[j[0]][1], j[2]), jobs))
    return {j: r for j, r in zip(jobs, results)}


def controls(table):
    failures = []

    def expect(ok, message):
        if not ok:
            failures.append(message)

    for i, (label, inputs, expected, fires) in enumerate(CASES):
        ref = table[i, "native", True]
        expect(ref == table[i, "wasm", True], f"{label}: native and WASM rewritten references differ")
        for t in rc.TARGETS:
            raw, model = table[i, t, False], table[i, t, True]
            for cell, accepted in expected.items():
                expect(model.get(cell) == accepted[0],
                       f"{label}: pristine {t} with the rewrite {cell} = {model.get(cell)}, Excel {accepted[0]}")
            if fires:
                expect(raw.get("A1") not in (ZERO, model.get("A1")),
                       f"{label}: pristine {t} without the rewrite has no residue ({raw.get('A1')})")
            else:
                expect(raw == model, f"{label}: the rewrite changes pristine {t}: {raw} vs {model}")
            caught = bool(grade(expected, ref, ("ok", raw)))
            expect(caught == (fires and raw.get("A1") not in expected["A1"]),
                   f"{label}: pristine {t} as the candidate flagged={caught}")
        expect(not grade(expected, ref, ("ok", dict(ref))), f"{label}: the reference fails its own grade")
        expect(grade(expected, ref, ("ok", {**ref, "A1": ["error", "#N/A"]})), f"{label}: #N/A in A1 passes")
        expect(grade(expected, ref, ("ok", {**ref, "Z9": ZERO})), f"{label}: an extra cell passes")
        for cell in inputs:
            if cell != "A1" and cell not in expected:
                expect(grade(expected, ref, ("ok", {**ref, cell: ["text", "moved"]})),
                       f"{label}: a changed context cell {cell} passes")
    return failures


def wiring(probes=None):
    """Each (formula, want) probe, unlisted, answers `want` in every pristine value oracle (the
    M9 driver on native and WASM, the M5 native referee and pristine WASM, the M2 oracle and seeded
    oracle, M3 and M4); pristine without the rules must answer something else."""
    failures = []
    for formula, want in probes or [(WIRED, ZERO)]:
        failures += wire(formula, want)
    return failures


def wire(formula, want):
    failures = []
    assert rc.accepted(formula) is None
    got = {t: pristine(t, {"A1": formula}, True)["A1"] for t in rc.TARGETS}
    raw = pristine("native", {"A1": formula}, False)["A1"]
    if got != {"native": want, "wasm": want} or raw == want:
        failures.append(f"{formula}: rewritten {got}, raw {raw}")
    op = {"op": "set", "sheet_id": 1, "row": 1, "col": 1, "input": formula}
    request = json.dumps({"batches": [{"clock_ms": 0, "seed": 0, "ops": [op]}]}) + "\n"
    referee = ROOT / "target/m5-referee/release/m5-referee"
    rc.build.cmd("cargo", "build", "--quiet", "--locked", "--release", "--manifest-path",
                 ROOT / "crates/diff-harness/m5/referee/Cargo.toml", "--target-dir", referee.parents[1])
    peers = {"M5 native referee": [referee, "oracle"],
             "M5 pristine WASM": ["node", ROOT / "tests/m5/wasm/oracle.mjs", rc.build.oracle(), "--jsonl"]}
    for name, argv in peers.items():
        kind, out = rc.isolated(argv, request, timeout=120)
        cells = {(c["row"], c["col"]): c["value"] for c in json.loads(out)["cells"]} if kind == "ok" else out
        if kind != "ok" or cells.get((1, 1)) != want:
            failures.append(f"{formula} {name}: {kind} {cells}")
    env = {**os.environ, "CARGO_TARGET_DIR": str(ROOT / "target")}
    m2 = ROOT / "crates/diff-harness/m2"
    for crate in ("oracle", "seeded-oracle"):
        rc.build.cmd("cargo", "build", "--quiet", "--manifest-path", m2 / crate / "Cargo.toml", env=env)
        record = {"clock_ms": 0, "seed": 0, "ops": [op]}
        kind, out = rc.isolated([ROOT / "target/debug" / f"m2-{crate}"], "[]\n" + json.dumps(record) + "\n", timeout=60)
        cells = {(r, c): (text, v) for _, r, c, text, v in json.loads(out)["state"]["cells"]} if kind == "ok" else out
        if kind != "ok" or cells.get((1, 1)) != (formula, want):
            failures.append(f"{formula} M2 {crate}: {kind} {cells}")
    for milestone in ("m3", "m4"):
        rc.build.cmd("cargo", "build", "--quiet", "--manifest-path",
                     ROOT / f"crates/diff-harness/{milestone}/oracle/Cargo.toml", env=env)
    scenario = {"sheets": [[1, "Sheet1"]], "names": [], "steps": [{"cells": [[1, 1, 1, formula]], "targets": []}]}
    kind, out = rc.isolated([ROOT / "target/debug/m3-oracle"], json.dumps(scenario), timeout=60)
    cells = {(r, c): v for _, r, c, _, v, _ in json.loads(out)["cells"]} if kind == "ok" else out
    if kind != "ok" or cells.get((1, 1)) != want:
        failures.append(f"{formula} M3 oracle: {kind} {cells}")
    scenario = {"sheets": [[1, "Sheet1"]], "names": [], "cells": [[1, 1, 1, formula]], "batches": []}
    kind, out = rc.isolated([ROOT / "target/debug/m4-oracle"], json.dumps(scenario), timeout=60)
    digest = lambda v: hashlib.sha256(json.dumps([1, 1, 1, formula, v], separators=(",", ":")).encode() + b"\n").hexdigest()
    state = json.loads(out)["state"] if kind == "ok" else out
    if state != digest(want) or state == digest(raw):
        failures.append(f"{formula} M4 oracle: {kind} state {state}, want {digest(want)}")
    return failures


def oracle_phase(wired=True):
    t0 = time.monotonic()
    rc.build_drivers()
    table = measure()
    failures = controls(table) + (wiring() if wired else [])
    for f in failures:
        print(f"ORACLE FAIL {f}", flush=True)
    fired = sum(c[3] for c in CASES)
    print(f"M9 cancellation oracle: {len(CASES)} cases ({fired} cancel), rewrite controls on native and WASM "
          f"{'and the M2/M3/M4/M5 rewrite wiring ' if wired else ''}{'FAILED' if failures else 'OK'} in {time.monotonic() - t0:.0f} s",
          flush=True)
    return table, failures


def candidate_phase(table, targets):
    t0 = time.monotonic()
    for path in [rc.M8_NATIVE] * ("native" in targets) + [rc.MODULE] * ("wasm" in targets):
        if not path.is_file():
            raise SystemExit(f"candidate missing: {path.relative_to(ROOT)} (run python3 -B tests/m9/build.py)")
    jobs = [(i, t) for i in range(len(CASES)) for t in targets]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = list(pool.map(lambda j: rc.session(j[1], entry(CASES[j[0]][1]), table[j[0], "native", True]), jobs))
    failing = set()
    for (i, t), result in zip(jobs, results):
        label, inputs, expected, _ = CASES[i]
        problems = grade(expected, table[i, "native", True], result)
        if problems:
            failing.add(i)
            print(f"FAIL {t} {label} {inputs['A1']}: {'; '.join(problems)[:300]}", flush=True)
    print(f"M9 cancellation candidate: {len(failing)}/{len(CASES)} cases failed "
          f"({', '.join(targets)}; {time.monotonic() - t0:.0f} s)", flush=True)
    return failing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--no-wiring", action="store_true", help="skip the oracle wiring check (run by --oracle-only)")
    parser.add_argument("--target", choices=("native", "wasm", "both"), default="both")
    args = parser.parse_args()
    if rc.shutil.which("wasm-bindgen") is None:
        os.environ["PATH"] = f"{os.environ['PATH']}:{rc.Path.home() / '.cache/sheet-m5-tools/bin'}"
    _, entries = rc.register.load()
    for e in entries:
        rc.BY_FORMULA[e["formula"]] = e
    table, failures = oracle_phase(not args.no_wiring)
    if failures:
        return 1
    if args.oracle_only:
        return 0
    targets = rc.TARGETS if args.target == "both" else (args.target,)
    return 1 if candidate_phase(table, targets) else 0


if __name__ == "__main__":
    sys.exit(main())
