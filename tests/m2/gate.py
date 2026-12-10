"""Run the complete referee phase before resolving any M2 candidate dependency."""

import argparse
import itertools
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from dynamic import scenarios as dynamic
from final_eval import scenarios as final_eval
from final_spill import scenarios as final_spill
from eligibility_graph.controls import selftest as check_graph_policy
from eligibility_spill.controls import selftest as check_spill_policy
from eligibility_spill.controls import scenarios as spill_controls
from graphs import scenarios as graphs
from policy import allowance
from redteam.cold_chain import cold_chain, scenarios as cold_work
from redteam.cycle_histories import scenarios as cycle_histories
from redteam.dependency_reads import scenarios as dependency_reads
from redteam.installed_readers import generated as lazy_walk, scenarios as installed_readers
from redteam.regressions import scenarios as regressions
from redteam.references import scenarios as references
from redteam.spills import scenarios as spills
from redteam.transactions import scenarios as transactions
from store import audit, reference_write, selftest


ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "crates/diff-harness/m2"
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
EMPTY = {"sheets": [[1, "Sheet1"]], "cells": []}
BLANK = ["blank"]


def wire(x):
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def equal(actual, expected, label):
    if actual != expected:
        if isinstance(expected, dict) and isinstance(actual, dict):
            for k in expected.keys() & actual.keys():
                equal(actual[k], expected[k], f"{label}.{k}")
        if isinstance(expected, list) and isinstance(actual, list):
            for i, (left, right) in enumerate(zip(actual, expected)):
                equal(left, right, f"{label}[{i}]")
        raise AssertionError(f"{label}: got {str(actual)[:400]}, expected {str(expected)[:400]}")


def build(which):
    result = subprocess.run(["cargo", "build", "--manifest-path", SUITE / which / "Cargo.toml"],
                            env={**os.environ, "CARGO_TARGET_DIR": str(TARGET)})
    if result.returncode:
        raise SystemExit(result.returncode)


def binary(name):
    return TARGET / "debug" / f"m2-{name}"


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


def request(batch, oracle=False):
    req = authored(batch)
    if oracle:
        req.update(authored=req["ops"], ops=batch.get("oracle_ops", req["ops"]))
    req["reject"] = batch.get("reject", False)
    return req


def formula_hash(raw):
    if not raw or not raw.startswith("="):
        return None
    h = 0xcbf29ce484222325
    for byte in raw.encode("utf-8"):
        h = ((h ^ byte) * 0x100000001b3) & ((1 << 64) - 1)
    return f"{h:016x}"


def indexed(state):
    return {tuple(row[:3]): row[3:] for row in state["cells"]}


def diff_lists(before, after, batch):
    old, new = indexed(before), indexed(after)
    edits = {(op["sheet_id"], op["row"], op["col"]) for op in batch["ops"] if op["op"] == "set"}
    direct, moved = [], []
    for p in sorted(edits | old.keys() | new.keys()):
        _, v1 = old.get(p, (None, BLANK))
        raw, v2 = new.get(p, (None, BLANK))
        if p in edits or v1 != v2:
            (direct if p in edits else moved).append(dict(
                sheet_id=p[0], row=p[1], col=p[2], before=v1, after=v2, formula_hash=formula_hash(raw)))
    return direct, moved


def oracle_phase(case, directory):
    batches = case["batches"]
    out = directory / "oracle"
    run("oracle", case["cells"], (request(b, True) for b in batches), out)
    valid = [b for b in batches if not b.get("reject")]
    db = directory / "reference.db"
    reference_write(db, valid)
    recovered = audit(db, valid)
    equal(recovered, [authored(b) for b in valid], "reference row replay")
    replay = directory / "oracle-replay"
    run("oracle", case["cells"],
        (request({**b, **r}, True) for b, r in zip(valid, recovered, strict=True)), replay)
    previous = EMPTY
    previous_owners = []
    tx = 0
    policies = []
    replays = records(replay)
    for i, (batch, result) in enumerate(zip(batches, records(out), strict=True), 1):
        state = result["state"]
        if "oracle_sines" in batch:
            equal(result["sin_calls"], batch["oracle_sines"], "physical full-evaluation control")
        if "oracle_sines_min" in batch and result["sin_calls"] < batch["oracle_sines_min"]:
            raise AssertionError(f"oracle made only {result['sin_calls']} sin calls, "
                                 f"expected at least {batch['oracle_sines_min']}")
        if batch.get("reject"):
            equal(state, previous, f"oracle rejection {i}")
            equal(result["owners"], previous_owners, f"rejected spill owners {i}")
            policies.append(None)
        else:
            tx += 1
            policy = allowance(case, i - 1, dict(previous, owners=previous_owners))
            policies.append(policy)
            recovered = next(replays)
            equal(recovered["state"], state, f"oracle replay {i}")
            equal(recovered["owners"], result["owners"], f"replayed spill owners {i}")
            if not policy["reasons"] or ("cone" in batch and not batch.get("cycle")):
                direct, moved = diff_lists(previous, state, batch)
                lower = sum(c["formula_hash"] is not None and c["before"] != c["after"]
                            for c in direct + moved)
                bound = batch["cone"] if policy["reasons"] else policy["cone"]
                if lower > bound:
                    raise AssertionError(f"oracle fixture {i}: {lower} moved formulas exceed cone {bound}")
            if case["name"] == "wire-vector" and tx == 2:
                wire_selftest(previous, state, batch, policy)
            if "expected_reasons" in batch:
                equal(policy["reasons"], batch["expected_reasons"], f"policy control {i}")
            if case["name"] == "fallback-policy-controls" and tx == 1:
                fallback_selftest(previous, state, batch, policy, tx)
        cells = indexed(state)
        for p in case.get("numeric_children", []):
            raw, value = cells.get(p, (None, BLANK))
            equal((raw, value[0]), (None, "number"), f"oracle spill child {i} {p}")
        for s, r, c, value in batch.get("witness", []):
            equal(cells.get((s, r, c), (None, BLANK))[1], value, f"oracle witness {i} {s},{r},{c}")
        previous = state
        previous_owners = result["owners"]
    equal(next(replays, None), None, "extra oracle replay")
    (directory / "policy").write_text(wire(policies), encoding="utf-8")
    replay.unlink()


def check_diff(raw, before, after, batch, tx, policy, sin_calls=None):
    direct, moved = diff_lists(before, after, batch)
    stats = json.loads(raw)["stats"]
    n, full, reason = (stats[k] for k in ("cells_evaluated", "full_recalc_fallback", "reason"))
    if type(n) is not int or n < 0 or type(full) is not bool:
        raise AssertionError(f"invalid recalc stats {stats}")
    reasons, required, cone = (policy[k] for k in ("reasons", "required", "cone"))
    if (full and reason not in reasons) or (not full and reason is not None):
        raise AssertionError(f"tx {tx}: unexpected fallback {full}/{reason}, allowed {reasons}")
    if required and not (full and reason == required):
        raise AssertionError(f"tx {tx}: converted work witness requires flagged {required}, got {stats}")
    if sin_calls is not None:
        if not full and sin_calls > cone + 2:
            raise AssertionError(f"tx {tx}: observed {sin_calls} actual sin calls; cone {cone} + 2; stats={stats}")
        if full and sin_calls < batch.get("oracle_sines", batch.get("oracle_sines_min", 0)):
            raise AssertionError(f"tx {tx}: claimed full pass missed physical sentinels: {sin_calls} calls")
        if sin_calls > n:
            raise AssertionError(f"tx {tx}: stats report {n} executions but observed {sin_calls} sin calls")
    lower = 0
    if "cycle" not in reasons or ("cone" in batch and not batch.get("cycle")):
        lower = sum(c["formula_hash"] is not None and c["before"] != c["after"] for c in direct + moved)
    if n < lower or (not full and n > cone + 2):
        raise AssertionError(f"tx {tx}: evaluated {n}, changed-formula minimum {lower}, cone {cone} + 2, "
                             f"full={full}, allowed={reasons}")
    expected = dict(tx_id=tx, changed_inputs=direct, recomputed_dependents=moved, stats=dict(
        cells_evaluated=n, full_recalc_fallback=full, reason=reason))
    equal(json.loads(raw), expected, f"tx {tx} diff")
    equal(raw, wire(expected), f"tx {tx} canonical bytes")


def wire_vector():
    def edit(col, raw):
        return dict(op="set", sheet_id=1, row=1, col=col, input=raw)
    return dict(name="wire-vector", cells=[[1, 1, j] for j in range(1, 6)], batches=[
        dict(clock_ms=0, seed=2, ops=[edit(1, "2"), edit(2, "=A1+1"), edit(3, "=A1*0"),
                                      edit(4, '=IF(A1=2,"é","b")'), edit(5, "2")]),
        dict(clock_ms=1, seed=2, ops=[edit(5, "2"), edit(1, "9"), edit(1, "3")], cone=3),
    ])


def wire_selftest(before, after, batch, policy):
    # Independently specified golden; only B1 and D1 move. E1 was edited to itself.
    def change(col, a, b, h=None):
        return dict(sheet_id=1, row=1, col=col, before=a, after=b, formula_hash=h)
    two, three, four = (["number", bits] for bits in
                        ("4000000000000000", "4008000000000000", "4010000000000000"))
    direct = [change(1, two, three), change(5, two, two)]
    moved = [change(2, three, four, "78963ea477c45e2a"),
             change(4, ["text", "é"], ["text", "b"], "d94a45f8457999b5")]
    stats = dict(cells_evaluated=3, full_recalc_fallback=False, reason=None)
    valid = dict(tx_id=2, changed_inputs=direct, recomputed_dependents=moved, stats=stats)
    equal(policy, dict(reasons=[], required=None, cone=3), "plain wire-vector policy")
    check_diff(wire(valid), before, after, batch, 2, policy)
    for malformed in (
        wire({**valid, "changed_inputs": direct[:-1]}),
        wire({**valid, "recomputed_dependents": moved + moved[:1]}),
        wire({**valid, "changed_inputs": direct[::-1]}),
        wire({**valid, "recomputed_dependents": [dict(moved[0], after=["number", "4010000000000001"]), moved[1]]}),
        wire({**valid, "stats": dict(stats, cells_evaluated=10000)}),
        wire({**valid, "stats": dict(stats, full_recalc_fallback=True, reason="cycle")}),
        json.dumps(valid),
    ):
        try:
            check_diff(malformed, before, after, batch, 2, policy)
        except AssertionError:
            continue
        raise AssertionError("diff comparator accepted its negative control")


def policy_controls():
    def put(r, c, raw):
        return dict(op="set", sheet_id=1, row=r, col=c, input=raw)

    def batch(ops, cone, reasons):
        return dict(ops=ops, clock_ms=0, seed=23, cone=cone, expected_reasons=reasons)

    return dict(name="fallback-policy-controls", cells=[], batches=[
        batch([put(1, 1, "=IF(FALSE,A1,1)"), put(1, 2, "=7")], 2, ["cycle"]),
        batch([put(1, 2, "=8")], 1, []),
        batch([put(1, 3, "=SEQUENCE(2)")], 1, ["spill_shape_change"]),
        batch([put(1, 2, "=9")], 1, []),
        batch([put(1, 3, "=SEQUENCE(2,1,25)")], 1, []),
    ])


def acyclic_cold_control():
    case = cold_chain(65)
    case["name"] = "cold-chain-65-acyclic-control"
    batch = case["batches"][0]
    batch["ops"][-1]["input"] = "=SIN($B$1)+0"
    batch["expected_reasons"] = []
    return case


def fallback_selftest(before, after, batch, policy, tx):
    direct, moved = diff_lists(before, after, batch)
    stats = dict(cells_evaluated=2, full_recalc_fallback=True, reason="cycle")
    valid = dict(tx_id=tx, changed_inputs=direct, recomputed_dependents=moved, stats=stats)
    check_diff(wire(valid), before, after, batch, tx, policy)
    for bad in (
        {**valid, "stats": dict(stats, reason="spill_shape_change")},
        {**valid, "changed_inputs": [dict(direct[0], after=BLANK), *direct[1:]]},
    ):
        try:
            check_diff(wire(bad), before, after, batch, tx, policy)
        except AssertionError:
            continue
        raise AssertionError("comparator accepted mislabeled fallback or wrong fallback value")


def candidate_phase(case, directory):
    batches, probes = case["batches"], case["cells"]
    live = directory / "live"
    run("candidate", probes, map(request, batches), live)
    for i, (b, oracle, actual) in enumerate(zip(batches, records(directory / "oracle"), records(live), strict=True)):
        state = oracle["state"]
        if actual["state"] != state:
            have, want = indexed(actual["state"]), indexed(state)
            for p in sorted(have.keys() | want.keys()):
                if have.get(p) != want.get(p):
                    raise AssertionError(f"batch {i+1} cell {p}: got {have.get(p)!r}, "
                                         f"expected {want.get(p)!r}")
            equal(actual["state"], state, f"batch {i+1} state")
    previous = EMPTY
    deltas = []
    policies = json.loads((directory / "policy").read_text(encoding="utf-8"))
    for i, (b, oracle, actual, policy) in enumerate(zip(
            batches, records(directory / "oracle"), records(live), policies, strict=True)):
        state = oracle["state"]
        if b.get("reject"):
            equal((actual["diff"], actual["delta"]), (None, None), "rejection")
        else:
            tx = len(deltas) + 1
            observed = actual["sin_calls"] if "oracle_sines" in b or "oracle_sines_min" in b else None
            check_diff(actual["diff"], previous, state, b, tx, policy, observed)
            equal(actual["delta"], dict(tx_id=tx, **authored(b)), "pure row delta")
            deltas.append(actual["delta"])
        previous = state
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


def trig_probe(seed):
    rng = random.Random(seed)
    n = 10_000
    def edit(r, c, raw):
        return dict(op="set", sheet_id=1, row=r, col=c, input=raw)
    def batch(ops, cone):
        return dict(ops=ops, clock_ms=0, seed=0, cone=cone, oracle_sines=n)
    initial = [op for r in range(1, n + 1)
               for op in (edit(r, 1, str(r)), edit(r, 2, f"=SIN(A{r})"))]
    rows = rng.sample(range(1, n + 1), 3)
    return dict(name="physical-recalc-probe", cells=[],
                batches=[batch(initial, n), batch([edit(rows[0], 1, "-1")], 1),
                         batch([edit(r, 1, str(-r)) for r in rows[1:]], 2),
                         batch([edit(n + 1, 1, "unreferenced")], 0)])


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
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--history", help="run one named history (local reproduction only)")
    args = parser.parse_args()
    cases = int(os.environ.get("M2_CASES", 12))
    seed = int(os.environ.get("M2_SEED", random.SystemRandom().getrandbits(62)))
    if cases < 1:
        raise ValueError("M2_CASES must be positive")
    print(f"==> M2 referee: M2_CASES={cases} M2_SEED={seed}", flush=True)
    selftest()
    check_graph_policy()
    check_spill_policy()
    build("oracle")
    with TemporaryDirectory() as tmp:
        suite = list(itertools.chain([atomicity(), wire_vector(), policy_controls(), acyclic_cold_control()],
                                     dynamic(), graphs(cases, seed),
                                     [trig_probe(seed), lazy_walk(seed)], transactions(), references(), spills(),
                                     dependency_reads(), installed_readers(), final_eval(), final_spill(),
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
        print(f"M2 oracle OK: {len(suite)} workbook histories; full snapshots, witnesses and SQLite replay", flush=True)
        if any(case["name"] == "physical-recalc-probe" for case in suite):
            print("M2 physical control: 10000 libm calls per full oracle pass; plain edit cones 1, 2, 0", flush=True)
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
                print(f"M2 FAIL: {message}", file=sys.stderr, flush=True)
                failures.append(message)
        if failures:
            raise AssertionError(f"M2 candidate: {len(failures)} failed histories (M2_SEED={seed})")
        print(f"M2 OK: {len(suite)} histories, exact diffs, recalc bounds and durable fresh-process replay")


if __name__ == "__main__":
    main()
