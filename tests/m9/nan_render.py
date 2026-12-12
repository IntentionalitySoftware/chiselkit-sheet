"""M9 §3 class rule: non-finite complex text (nan-render; Noggin 2026-12-12, register-gaps option 1).

    python3 -B tests/m9/nan_render.py --oracle-only   # rule controls and oracle wiring
    python3 -B tests/m9/nan_render.py                 # oracle phase, then the candidate phase
    python3 -B tests/m9/nan_render.py --no-wiring     # as verify-m9.sh: controls again, wiring skipped

The oracle model is register.rs's complex_text_rewrite: every IM*/COMPLEX call whose text holds
pristine's "NaN"/"inf"/"-inf" token is #NUM!, except that IMSECH/IMCSCH first fall back to the
pinned f64 sequence of §3 where pristine's own result overflows (|Re z| >= ~356). Oracle phase:
pristine with the rule gives each case's value on native and WASM, pristine without it keeps its
text exactly where the rule fires and is untouched elsewhere, the grading controls catch a
candidate that keeps the NaN text or answers #VALUE! for #NUM!, and unlisted probes reach the M2,
M3, M4 and M5 oracles as the rule says. Candidate phase: the production session API (m8-native,
tier3_xlsx.wasm on Node), each case in its own bounded process, every populated cell graded
against the rewritten pristine reference of its own target (no excel_also: the fallback is
pinned, docs/contracts/m9.md §3).
"""

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import cancellation as cz
import register_check as rc

NUM = ["error", "#NUM!"]


def text(s):
    return ["text", s]


SECH356 = text("4.92259876162944E-155")
TIERS = {"A2": "1", "B1": "44000"}

# (label, inputs {ref: text}, expected A1 or None (target-dependent, the reference stands), fires)
CASES = [
    ("IMSECH(356) falls back", {"A1": "=IMSECH(356)"}, SECH356, True),
    ("IMSECH(-356) falls back", {"A1": "=IMSECH(-356)"}, SECH356, True),
    ("IMSECH(400) falls back", {"A1": "=IMSECH(400)"}, text("3.83033919342801E-174"), True),
    ("IMCSCH(356) falls back", {"A1": "=IMCSCH(356)"}, SECH356, True),
    ("IMCSCH(-400) falls back", {"A1": "=IMCSCH(-400)"}, text("-3.83033919342801E-174"), True),
    ("j-suffix text argument falls back", {"A1": '=IMCSCH("-400+0j")'}, text("-3.83033919342801E-174"), True),
    ("non-integer text argument falls back", {"A1": '=IMSECH("-357.25")'}, None, True),
    ("pristine's finite 0 for |Re z| >= 356, y != 0 stands", {"A1": '=IMSECH(COMPLEX(-400,-3,"j"))'}, text("0"), False),
    ("tiers IF shape", {"A1": "=IF(A2>0,IMSECH(C1),C1)", "C1": "-356", **TIERS}, SECH356, True),
    ("tiers SUM shape", {"A1": "=SUM(IMSECH(C1),B1)", "C1": "-356", **TIERS}, ["number", "40e57c0000000000"], True),
    ("tiers lower-case $ shape", {"A1": "=imsech($C$1)", "C1": "-356", **TIERS}, SECH356, True),
    ("tiers IF shape at a pole", {"A1": "=IF(A2>0,IMCSCH(C1),C1)", "C1": "0", **TIERS}, NUM, True),
    ("pole IMCSCH(0)", {"A1": "=IMCSCH(0)"}, NUM, True),
    ("pole IMCSC(0)", {"A1": "=IMCSC(0)"}, NUM, True),
    ("pole IMCOT(0)", {"A1": "=IMCOT(0)"}, NUM, True),
    ("pole IMLN(0)", {"A1": "=IMLN(0)"}, NUM, True),
    ("pole IMLOG10(0)", {"A1": "=IMLOG10(0)"}, NUM, True),
    ("pole IMLOG2(0)", {"A1": "=IMLOG2(0)"}, NUM, True),
    ("huge IMEXP", {"A1": "=IMEXP(9007199254740992)"}, NUM, True),
    ("huge IMSUM", {"A1": "=IMSUM(1E308,1E308)"}, NUM, True),
    ("huge IMDIV", {"A1": "=IMDIV(2,-1E308)"}, NUM, True),
    ("IFERROR sees the error", {"A1": '=IFERROR(IMLN(0),"pole")'}, text("pole"), True),
    ("ISERROR sees the error", {"A1": "=ISERROR(IMCOT(0))"}, ["boolean", True], True),
    ("IMREAL of the fallback", {"A1": "=IMREAL(IMSECH(400))"}, ["number", "1bee50c483c04dca"], True),
    ("dependent of a rewritten cell", {"A1": "=C1&\"|\"", "C1": "=IMLN(0)"}, NUM, True),
    ("finite IMSECH(5)", {"A1": "=IMSECH(5)"}, text("0.0134752822213046"), False),
    ("finite IMCSCH(1)", {"A1": "=IMCSCH(1)"}, text("0.850918128239322"), False),
    ("finite IMSUM", {"A1": '=IMSUM("1+2i","3")'}, text("4+2i"), False),
    ("finite IMSECH(355)", {"A1": "=IMSECH(355)"}, text("1.33810107625323E-154"), False),
    ("finite IMSECH(-355) in the tiers IF shape", {"A1": "=IF(A2>0,IMSECH(C1),C1)", "C1": "-355", **TIERS},
     text("1.33810107625323E-154"), False),
]

# Not in the register: prove the class rule (not the register cut) reaches every value oracle.
WIRED = [("=IMSUM(1E308,1E308)", NUM), ("=IMSECH(-401)", text("1.40910304197537E-174"))]


def measure():
    jobs = [(i, t, rule) for i in range(len(CASES)) for t in rc.TARGETS for rule in (False, True)]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = list(pool.map(lambda j: cz.pristine(j[1], CASES[j[0]][1], j[2]), jobs))
    return {j: r for j, r in zip(jobs, results)}


def controls(table):
    failures = []

    def expect(ok, message):
        if not ok:
            failures.append(message)

    for i, (label, inputs, want, fires) in enumerate(CASES):
        for t in rc.TARGETS:
            raw, ref = table[i, t, False], table[i, t, True]
            expected = {"A1": [ref["A1"]]}
            if want is not None:
                expect(ref["A1"] == want, f"{label}: pristine {t} with the rule A1 = {ref['A1']}, want {want}")
            if fires:
                expect(raw.get("A1") != ref["A1"], f"{label}: pristine {t} without the rule already answers {raw.get('A1')}")
            else:
                expect(raw == ref, f"{label}: the rule changes pristine {t}: {raw} vs {ref}")
            # (1) pristine's own answer as the candidate fails exactly where the rule fires
            expect(bool(cz.grade(expected, ref, ("ok", raw))) == fires, f"{label}: pristine {t} as the candidate")
            expect(not cz.grade(expected, ref, ("ok", dict(ref))), f"{label}: the reference fails its own grade")
            # (4) #VALUE! where #NUM! is expected fails (and #N/A anywhere)
            for wrong in (["error", "#VALUE!"], ["error", "#N/A"]):
                if ref["A1"] != wrong:
                    expect(cz.grade(expected, ref, ("ok", {**ref, "A1": wrong})), f"{label}: {wrong} in A1 passes")
            expect(cz.grade(expected, ref, ("ok", {**ref, "Z9": NUM})), f"{label}: an extra cell passes")
            for cell in inputs:
                if cell != "A1":
                    expect(cz.grade(expected, ref, ("ok", {**ref, cell: ["text", "moved"]})),
                           f"{label}: a changed context cell {cell} passes")
    return failures


def oracle_phase(wired=True):
    t0 = time.monotonic()
    rc.build_drivers()
    table = measure()
    failures = controls(table) + (cz.wiring(WIRED) if wired else [])
    for f in failures:
        print(f"ORACLE FAIL {f}", flush=True)
    fired = sum(c[3] for c in CASES)
    print(f"M9 nan-render oracle: {len(CASES)} cases ({fired} fire), rule controls on native and WASM "
          f"{'and the M2/M3/M4/M5 wiring ' if wired else ''}{'FAILED' if failures else 'OK'} in {time.monotonic() - t0:.0f} s",
          flush=True)
    return table, failures


def candidate_phase(table, targets):
    t0 = time.monotonic()
    for path in [rc.M8_NATIVE] * ("native" in targets) + [rc.MODULE] * ("wasm" in targets):
        if not path.is_file():
            raise SystemExit(f"candidate missing: {path.relative_to(ROOT)} (run python3 -B tests/m9/build.py)")
    jobs = [(i, t) for i in range(len(CASES)) for t in targets]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = list(pool.map(lambda j: rc.session(j[1], cz.entry(CASES[j[0]][1]), table[j[0], j[1], True]), jobs))
    failing = set()
    for (i, t), result in zip(jobs, results):
        label, inputs, _, _ = CASES[i]
        ref = table[i, t, True]
        problems = cz.grade({"A1": [ref["A1"]]}, ref, result)
        if problems:
            failing.add(i)
            print(f"FAIL {t} {label} {inputs['A1']}: {'; '.join(problems)[:300]}", flush=True)
    print(f"M9 nan-render candidate: {len(failing)}/{len(CASES)} cases failed "
          f"({', '.join(targets)}; {time.monotonic() - t0:.0f} s)", flush=True)
    return failing


ROOT = rc.ROOT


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
