"""Run the complete referee phase before resolving any M2 candidate dependency."""

import argparse
import itertools
import json
import os
import random
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

import host_isolation
from atomic_literals import scenarios as atomic_literals
from dynamic import scenarios as dynamic
from final_eval import scenarios as final_eval
from final_spill import scenarios as final_spill
from formula_identity import scenarios as formula_identity
from redteam.spill_controls import scenarios as spill_controls
from graphs import scenarios as graphs
from redteam.cold_chain import cold_chain, scenarios as cold_work
from redteam.cycle_histories import scenarios as cycle_histories
from redteam.dependency_reads import scenarios as dependency_reads
from redteam.installed_readers import generated as lazy_walk, scenarios as installed_readers
from redteam.regressions import LAZY_SEEDS, scenarios as regressions
from redteam.references import scenarios as references
from redteam.spills import scenarios as spills
from redteam.transactions import scenarios as transactions
from spill_redteam import scenarios as spill_redteam
from store import audit, reference_write, selftest
from wire_redteam import scenarios as wire_edges


ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "crates/diff-harness/m2"
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
EMPTY = {"sheets": [[1, "Sheet1"]], "cells": []}
BLANK = ["blank"]
PROFILE = "debug"
REGISTER = ROOT / "tests/m13/deviations.toml"
# M13 §4.1: history name -> {batch: class} where pristine's live order departs from canonical order
DEPARTURES = {}
CLASSES = {c["id"] for c in tomllib.loads(REGISTER.read_text())["class"]}


def graded(record):
    """The state the candidate must give: pristine's live state, or for a departure in a registered
    class (tests/m13/deviations.toml) the canonical-order state that decision A decided."""
    return record["canonical"] if record.get("departure") in CLASSES else record["state"]


def wire(x):
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def equal(actual, expected, label):
    if actual != expected:
        if isinstance(expected, dict) and isinstance(actual, dict):
            if actual.keys() != expected.keys():
                raise AssertionError(f"{label}: extra keys {sorted(actual.keys() - expected.keys())}, "
                                     f"missing keys {sorted(expected.keys() - actual.keys())}")
            for k in expected.keys() & actual.keys():
                equal(actual[k], expected[k], f"{label}.{k}")
        if isinstance(expected, list) and isinstance(actual, list):
            for i, (left, right) in enumerate(zip(actual, expected)):
                equal(left, right, f"{label}[{i}]")
        raise AssertionError(f"{label}: got {str(actual)[:400]}, expected {str(expected)[:400]}")


def build(which):
    flags = ["--release"] if PROFILE == "release" else []
    result = subprocess.run(["cargo", "build", *flags, "--manifest-path", SUITE / which / "Cargo.toml"],
                            env={**os.environ, "CARGO_TARGET_DIR": str(TARGET)})
    if result.returncode:
        raise SystemExit(result.returncode)


def binary(name):
    return TARGET / PROFILE / f"m2-{name}"


def run(name, cells, records, out):
    with out.with_suffix(".in").open("w+", encoding="utf-8") as inp, out.open("wb") as dest:
        print(wire(cells), file=inp)
        for record in records:
            print(wire(record), file=inp)
        inp.seek(0)
        subprocess.run([binary(name)], stdin=inp, stdout=dest, check=True)


def records(file):
    with file.open(encoding="utf-8") as stream:
        yield from map(json.loads, stream)


def authored(batch):
    return {k: batch[k] for k in ("clock_ms", "seed", "ops")}


def request(batch):
    req = authored(batch)
    req["reject"] = batch.get("reject", False)
    return req


def formula_hash(raw, stored):
    if not stored or not raw or not raw.startswith("="):
        return None
    h = 0xcbf29ce484222325
    for byte in raw.encode("utf-8"):
        h = ((h ^ byte) * 0x100000001b3) & ((1 << 64) - 1)
    return f"{h:016x}"


def indexed(state):
    return {tuple(row[:3]): row[3:] for row in state["cells"]}


def diff_lists(before, after, batch, formulas):
    old, new = indexed(before), indexed(after)
    edits = {(op["sheet_id"], op["row"], op["col"]) for op in batch["ops"] if op["op"] == "set"}
    direct, moved = [], []
    for p in sorted(edits | old.keys() | new.keys()):
        _, v1 = old.get(p, (None, BLANK))
        raw, v2 = new.get(p, (None, BLANK))
        if p in edits or v1 != v2:
            (direct if p in edits else moved).append(dict(
                sheet_id=p[0], row=p[1], col=p[2], before=v1, after=v2,
                formula_hash=formula_hash(raw, p in formulas)))
    return direct, moved


def oracle_phase(case, directory):
    batches = case["batches"]
    out = directory / "oracle"
    oracle = "seeded-oracle" if case.get("seeded") else "oracle"
    run(oracle, case["cells"], map(request, batches), out)
    valid = [b for b in batches if not b.get("reject")]
    db = directory / "reference.db"
    reference_write(db, valid)
    recovered = audit(db, valid)
    equal(recovered, [authored(b) for b in valid], "reference row replay")
    replay = directory / "oracle-replay"
    run(oracle, case["cells"], map(request, recovered), replay)
    previous = EMPTY
    tx = 0
    replays = records(replay)
    previous_formulas = []
    for i, (batch, result) in enumerate(zip(batches, records(out), strict=True), 1):
        state = result["state"]
        if batch.get("reject"):
            equal(state, previous, f"oracle rejection {i}")
            equal(result["formulas"], previous_formulas, f"oracle rejection {i} formula identity")
        else:
            tx += 1
            equal(next(replays), result, f"oracle replay {i}")
            if case["name"] == "wire-vector" and tx == 2:
                wire_selftest(previous, state, batch, set(map(tuple, result["formulas"])))
        if departure := result.get("departure"):
            DEPARTURES.setdefault(case["name"], {})[i] = departure
        cells = indexed(graded(result))
        if probes := case.get("formula_probes"):
            stored = set(map(tuple, result["formulas"]))
            for target, probe in probes.items():
                equal(cells[probe][1], ["boolean", target in stored], f"oracle ISFORMULA {target}")
        for p in case.get("numeric_children", []):
            raw, value = cells.get(p, (None, BLANK))
            equal((raw, value[0]), (None, "number"), f"oracle spill child {i} {p}")
        for s, r, c, value in batch.get("witness", []):
            equal(cells.get((s, r, c), (None, BLANK))[1], value, f"oracle witness {i} {s},{r},{c}")
        previous = state
        previous_formulas = result["formulas"]
    equal(next(replays, None), None, "extra oracle replay")
    replay.unlink()
    if cut := case.get("reopen_after"):
        prefix = [b for b in batches[:cut] if not b.get("reject")]
        prefix_db = directory / "reference-prefix.db"
        reference_write(prefix_db, prefix)
        loaded = audit(prefix_db, prefix)
        run(oracle, case["cells"], map(request, [*loaded, *batches[cut:]]), replay)
        expected = [r for i, r in enumerate(records(out))
                    if i >= cut or not batches[i].get("reject")]
        equal(list(records(replay)), expected, "oracle resume from journal prefix")


def committed_seed():
    return int(re.search(r"^committed_seed M2_SEED (\d+) ", (ROOT / "scripts/seeds.sh").read_text(), re.M).group(1))


def audit_departures(departures, register, committed):
    """M13 §4.1: check where pristine's live order departs from the canonical oracle against the register.
    Returns (problems, report lines)."""
    classes = {c["id"]: set(c.get("m2", [])) for c in register["class"]}
    problems, lines = [], []
    for name, batches in sorted(departures.items()):
        found = set(batches.values())
        lines.append(f"{name}: batches {sorted(batches)} {sorted(found)}"
                     + ("" if found <= classes.keys() else " (unclassified batches are graded against pristine's live order)"))
        for cls in sorted(found & classes.keys()):
            if committed and name not in classes[cls]:
                problems.append(f"{name}: departs ({cls}) but tests/m13/deviations.toml does not list it")
    if committed:
        for cls, names in sorted(classes.items()):
            for name in sorted(names):
                if cls not in set(departures.get(name, {}).values()):
                    problems.append(f"{name}: listed under {cls} in tests/m13/deviations.toml but no longer departs (stale)")
    return problems, lines


def audit_controls(register):
    """The audit fails an unclassified departure, an unlisted one and a stale entry, and passes the register."""
    reg = {"class": [{"id": "collision-winner", "m2": ["a"]}, {"id": "draw-position", "m2": []}]}
    return (audit_departures({"a": {3: "collision-winner"}}, reg, True)[0] == []
            and len(audit_departures({"a": {3: "collision-winner"}, "b": {1: "draw-position"}}, reg, True)[0]) == 1
            and audit_departures({"a": {3: "collision-winner"}, "c": {2: "unclassified"}}, reg, True)[0] == []
            and audit_departures({"a": {3: "collision-winner"}, "b": {1: "draw-position"}}, reg, False)[0] == []
            and graded({"state": 1, "canonical": 2, "departure": "collision-winner"}) == 2
            and graded({"state": 1, "canonical": 2, "departure": "unclassified"}) == 1
            and len(audit_departures({}, reg, True)[0]) == 1
            and {c["id"] for c in register["class"]} == {"collision-winner", "draw-position"})


def check_diff(raw, before, after, batch, tx, formulas):
    direct, moved = diff_lists(before, after, batch, formulas)
    expected = dict(tx_id=tx, changed_inputs=direct, recomputed_dependents=moved)
    equal(json.loads(raw), expected, f"tx {tx} diff")
    equal(raw, wire(expected), f"tx {tx} canonical bytes")


def wire_vector():
    def edit(col, raw):
        return dict(op="set", sheet_id=1, row=1, col=col, input=raw)
    return dict(name="wire-vector", cells=[[1, 1, j] for j in range(1, 6)], batches=[
        dict(clock_ms=0, seed=2, ops=[edit(1, "2"), edit(2, "=A1+1"), edit(3, "=A1*0"),
                                      edit(4, '=IF(A1=2,"é","b")'), edit(5, "2")]),
        dict(clock_ms=1, seed=2, ops=[edit(5, "2"), edit(1, "9"), edit(1, "3")]),
    ])


def wire_selftest(before, after, batch, formulas):
    # Independently specified golden; only B1 and D1 move. E1 was edited to itself.
    def change(col, a, b, h=None):
        return dict(sheet_id=1, row=1, col=col, before=a, after=b, formula_hash=h)
    two, three, four = (["number", bits] for bits in
                        ("4000000000000000", "4008000000000000", "4010000000000000"))
    direct = [change(1, two, three), change(5, two, two)]
    moved = [change(2, three, four, "78963ea477c45e2a"),
             change(4, ["text", "é"], ["text", "b"], "d94a45f8457999b5")]
    valid = dict(tx_id=2, changed_inputs=direct, recomputed_dependents=moved)
    check_diff(wire(valid), before, after, batch, 2, formulas)
    for malformed in (
        wire({**valid, "changed_inputs": direct[:-1]}),
        wire({**valid, "recomputed_dependents": moved + moved[:1]}),
        wire({**valid, "changed_inputs": direct[::-1]}),
        wire({**valid, "recomputed_dependents": [dict(moved[0], after=["number", "4010000000000001"]), moved[1]]}),
        wire({**valid, "extra": 0}),
        json.dumps(valid),
    ):
        try:
            check_diff(malformed, before, after, batch, 2, formulas)
        except AssertionError:
            continue
        raise AssertionError("diff comparator accepted its negative control")


def cycle_and_spill_control():
    def put(r, c, raw):
        return dict(op="set", sheet_id=1, row=r, col=c, input=raw)

    def batch(ops):
        return dict(ops=ops, clock_ms=0, seed=23)

    return dict(name="cycle-and-spill-control", cells=[], batches=[
        batch([put(1, 1, "=IF(FALSE,A1,1)"), put(1, 2, "=7")]),
        batch([put(1, 2, "=8")]),
        batch([put(1, 3, "=SEQUENCE(2)")]),
        batch([put(1, 2, "=9")]),
        batch([put(1, 3, "=SEQUENCE(2,1,25)")]),
    ])


def acyclic_cold_control():
    case = cold_chain(65)
    case["name"] = "cold-chain-65-acyclic-control"
    batch = case["batches"][0]
    batch["ops"][-1]["input"] = "=SIN($B$1)+0"
    return case


def candidate_phase(case, directory):
    batches, probes = case["batches"], case["cells"]
    live = directory / "live"
    run("candidate", probes, map(request, batches), live)
    for i, (oracle, actual) in enumerate(zip(records(directory / "oracle"), records(live), strict=True)):
        state = graded(oracle)
        if actual["state"] != state:
            have, want = indexed(actual["state"]), indexed(state)
            for p in sorted(have.keys() | want.keys()):
                if have.get(p) != want.get(p):
                    raise AssertionError(f"batch {i+1} cell {p}: got {have.get(p)!r}, "
                                         f"expected {want.get(p)!r}")
            equal(actual["state"], state, f"batch {i+1} state")
    deltas = []
    for b, actual in zip(batches, records(live), strict=True):
        if b.get("reject"):
            equal((actual["diff"], actual["delta"]), (None, None), "rejection")
        else:
            tx = len(deltas) + 1
            equal(actual["delta"], dict(tx_id=tx, **authored(b)), "pure row delta")
            deltas.append(actual["delta"])
    db = directory / "engine.db"
    store = binary("store-check")
    subprocess.run([store, "write", db], input="".join(wire(d) + "\n" for d in deltas),
                   text=True, check=True)
    valid = [b for b in batches if not b.get("reject")]
    recovered = audit(db, valid)
    equal(recovered, [authored(b) for b in valid], "independent SQLite replay")
    for source in [directory / "reference.db", db]:
        loaded = json.loads(subprocess.check_output([store, "read", source]))
        equal(loaded, deltas, "native reader")
    replay = directory / "replay"
    run("candidate", probes, loaded, replay)
    accepted = (v for v in records(live) if v["diff"] is not None)
    for i, (a, b) in enumerate(zip(accepted, records(replay), strict=True), 1):
        for field in ("state", "delta", "diff"):
            equal(a[field], b[field], f"fresh SQLite replay tx {i} {field}")
    previous = EMPTY
    tx = 0
    for batch, oracle, actual in zip(batches, records(directory / "oracle"), records(live), strict=True):
        state = graded(oracle)
        if not batch.get("reject"):
            tx += 1
            check_diff(actual["diff"], previous, state, batch, tx, set(map(tuple, oracle["formulas"])))
        previous = state
    if cut := case.get("reopen_after"):
        partial = directory / "partial.db"
        expected = list(records(live))
        prefix = [r for r in expected[:cut] if r["delta"] is not None]

        def append(receipts):
            rows = "".join(wire(r["delta"]) + "\n" for r in receipts if r["delta"] is not None)
            subprocess.run([store, "write", partial], input=rows, text=True, check=True)

        append(prefix)
        loaded = json.loads(subprocess.check_output([store, "read", partial]))
        equal(loaded, [r["delta"] for r in prefix], "native journal prefix")
        resumed = directory / "resumed"
        run("candidate", probes, itertools.chain(loaded, map(request, batches[cut:])), resumed)
        receipts = list(records(resumed))
        equal(receipts, prefix + expected[cut:], "resume rejected and accepted batches")
        append(receipts[len(prefix):])
        equal(audit(partial, valid), [authored(b) for b in valid], "reopened writer")
    if case.get("second_book"):
        # The live transcript above matched an isolated oracle. A second book on
        # the same thread must start empty and produce that same transcript.
        requests = list(map(request, batches))
        output = directory / "two-books"
        run("candidate", probes, [*requests, None, *requests], output)
        equal(list(records(output)), list(records(live)) * 2, "independent workbook")


def independent_workbooks():
    return dict(name="new-book-after-extreme-clock", second_book=True, cells=[],
                batches=[dict(clock_ms=2**63 - 1, seed=0, ops=[])])


def atomicity():
    def set_(s, r, c, text):
        return dict(op="set", sheet_id=s, row=r, col=c, input=text)

    new = dict(op="add_sheet", sheet_id=703, name="Data")
    return dict(name="atomicity", cells=[[i, 1, j] for i in (1, 703, 2) for j in (1, 2)], batches=[
        dict(ops=ops, clock_ms=1001*i, seed=2**63 if i == 1 else i, reject=reject)
        for i, (reject, ops) in enumerate([
            (False, [set_(1, 1, 1, "2"), set_(1, 1, 2, "=A1+1")]),
            (True, [set_(1, 1, 1, "43")]),
            (True, [new, set_(1, 1, 1, "44"), set_(703, 0, 1, "=1")]),
            (True, [set_(1, 1, 1, "45"), {**new, "name": "sheet1"}]),
            (True, [set_(1, 1, 1, "46"), set_(0, 1, 1, "47")]),
            (True, [set_(1, 1, 1, "48"), {**new, "sheet_id": 1}]),
            (False, [new, set_(703, 1, 2, "=Sheet1!B1+1"),
                     dict(op="add_sheet", sheet_id=2, name="Other"), set_(2, 1, 1, "=Data!B1+1")]),
            (False, []),
            (False, [set_(1, 1, 1, ""), set_(1, 1, 1, "2")]),
            (False, [set_(1, 1, 1, "3"), set_(703, 1, 1, "é\n\"\\" * 1600)]),
        ])])


def main():
    global PROFILE
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=("debug", "release"), default="debug")
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--history", help="run one named history (local reproduction only)")
    args = parser.parse_args()
    PROFILE = args.profile
    cases = int(os.environ.get("M2_CASES", 12))
    seed = int(os.environ.get("M2_SEED", random.SystemRandom().getrandbits(62)))
    if cases < 1:
        raise ValueError("M2_CASES must be positive")
    print(f"==> M2 {PROFILE} referee: M2_CASES={cases} M2_SEED={seed}", flush=True)
    selftest()
    build("oracle")
    build("seeded-oracle")
    with TemporaryDirectory() as tmp:
        suite = list(itertools.chain([atomicity(), wire_vector(), independent_workbooks(),
                                      cycle_and_spill_control(), acyclic_cold_control()],
                                     dynamic(), graphs(cases, seed),
                                     [] if seed in LAZY_SEEDS else [lazy_walk(seed)],
                                     transactions(), atomic_literals(), formula_identity(),
                                     wire_edges(), references(), spills(),
                                     dependency_reads(), installed_readers(), final_eval(), final_spill(), spill_redteam(),
                                     cold_work(), spill_controls(),
                                     cycle_histories(max(4, cases), seed), regressions()))
        if args.history:
            suite = [case for case in suite if case["name"] == args.history]
            if not suite:
                parser.error(f"no history named {args.history!r} in this suite")
        for i, case in enumerate(suite):
            directory = Path(tmp) / str(i)
            directory.mkdir()
            try:
                oracle_phase(case, directory)
            except Exception as err:
                raise RuntimeError(f"oracle: {case['name']} (M2_SEED={seed})") from err
        register = tomllib.loads(REGISTER.read_text())
        if not audit_controls(register):
            raise AssertionError("M13 departure audit: its controls did not fail as expected")
        problems, lines = audit_departures(DEPARTURES, register, seed == committed_seed() and not args.history)
        for line in lines:
            print(f"M2 {PROFILE} departure from pristine's live order (M13 §4.1): {line}", flush=True)
        if problems:
            raise AssertionError("M13 departure audit (tests/m13/deviations.toml): " + "; ".join(problems))
        print(f"M2 {PROFILE} departures: {sum(1 for b in DEPARTURES.values() if set(b.values()) & CLASSES)} histories "
              f"graded against canonical order in a registered class, every one listed", flush=True)
        ambient = None if args.history else host_isolation.reference(PROFILE)
        print(f"M2 {PROFILE} oracle OK: {len(suite)} workbook histories; full snapshots, witnesses and SQLite replay", flush=True)
        if args.oracle_only:
            return
        print("==> Building M2 batch API adapter", flush=True)
        build("candidate")
        build("store-check")
        tree = subprocess.check_output(["cargo", "tree", "--manifest-path", SUITE / "store-check/Cargo.toml",
                                        "--target", "wasm32-unknown-unknown", "-e", "normal"], text=True)
        for forbidden in ("rusqlite v", "libsqlite3-sys v", "/oracle/ironcalc-upstream"):
            if forbidden in tree:
                raise AssertionError(f"WASM dependency boundary: {forbidden}")
        failures = []
        for i, case in enumerate(suite):
            try:
                candidate_phase(case, Path(tmp) / str(i))
            except (AssertionError, subprocess.CalledProcessError) as err:
                message = f"{case['name']}: {err}"
                print(f"M2 {PROFILE} FAIL: {message}", file=sys.stderr, flush=True)
                failures.append(message)
        if failures:
            raise AssertionError(f"M2 {PROFILE} candidate: {len(failures)} failed histories (M2_SEED={seed})")
        if ambient is not None:
            host_isolation.compare(PROFILE, ambient)
        print(f"M2 {PROFILE} OK: {len(suite)} histories, exact diffs and durable fresh-process replay")


if __name__ == "__main__":
    main()
