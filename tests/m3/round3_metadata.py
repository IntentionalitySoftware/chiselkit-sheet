"""Formula identity matters both to selector probes and to integrity conclusions."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from gate import build, check, run
from redteam_lineage import tag


A, J, K, Z = ((1, 1, col) for col in [1, 10, 11, 26])


def check_trace(label, row, selected, dormant, value):
    raw, = row["proofs"]
    exact = isinstance(raw, str)
    if not exact and "possible_error" in raw:
        return
    proof = json.loads(raw) if exact else raw["possible"]
    root = next(n for n in proof["nodes"] if tuple(n["cell"]) == Z)
    check(root["value"] == tag(value), f"{label}: wrong cell value")
    confirmed = set(map(tuple, root["reads"]))
    possible = set(map(tuple, root.get("possible_reads", [])))
    check(selected in confirmed | possible and dormant not in confirmed,
          f"{label}: selected {selected}, dormant {dormant}, "
          f"confirmed {sorted(confirmed)}, possible {sorted(possible)}")


def orphan_history():
    a2, c, d = (1, 2, 1), (1, 1, 3), (1, 1, 4)
    steps = [
        dict(cells=[[*A, "3"], [*a2, "11"], [*c, "=SUM(A1)"],
                    [*d, "=IF(ISFORMULA(C1),A2,0)"]], targets=[]),
        dict(cells=[[*a2, "23"]], targets=[]),
        dict(cells=[[*d, "=0"]], targets=[]),
    ]
    return dict(sheets=[[1, "Sheet1"]], names=[], steps=steps)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", choices=["debug", "release"], required=True)
    args = p.parse_args()
    cell = lambda a, v: [*a, v]
    scenarios = []
    for name, arms, results in [
        ("distinct arms", "J1,K1", [(J, K, 701), (K, J, 702)]),
        ("dormant self", "J1,Z1", [(J, Z, 701), (Z, J, "#CIRC!")]),
        ("active self", "Z1,K1", [(Z, K, "#CIRC!"), (K, Z, 702)]),
    ]:
        steps = [
            dict(cells=[cell(A, "=SUBTOTAL(9,7)"), cell(J, "701"), cell(K, "702"),
                        cell(Z, f"=IF(SUBTOTAL(9,A1)=0,{arms})")], targets=[Z]),
            dict(cells=[cell(A, "=7")], targets=[Z]),
        ]
        scenarios.append((name, dict(sheets=[[1, "Sheet1"]], names=[], steps=steps), results))
    oracle = build(args.profile, "oracle")
    orphan = orphan_history()
    for snap, value in zip(run(oracle, orphan), (11, 23, 0), strict=True):
        values = {tuple(c[:3]): c[4] for c in snap["cells"]}
        check(not snap["parse_errors"] and values[1, 1, 4] == tag(value), "orphan causal control")
    for name, scenario, results in scenarios:
        for snap, (_, _, value) in zip(run(oracle, scenario), results, strict=True):
            values = {tuple(c[:3]): c[4] for c in snap["cells"]}
            check(not snap["parse_errors"] and (values[A], values[Z]) == (tag(7), tag(value)),
                  f"{name}: upstream witness did not select its labelled arm")
    exe = build(args.profile, "candidate")
    errors = []
    with TemporaryDirectory() as temp:
        db = Path(temp, "orphan.db")
        replay = {**orphan, "steps": [dict(cells=[], targets=[]) for _ in orphan["steps"]]}
        for mode, src in [("record", orphan), ("replay", replay)]:
            for tx, row in enumerate(run(exe, src, mode, db), 1):
                confirmed = [f for f in json.loads(row["flags"]) if f["kind"] == "OrphanNumericRow"
                             and f.get("certainty", "exact") == "exact" and [1, 2, 1] in f["cells"]]
                if bool(confirmed) != (tx == 3):
                    errors.append(f"orphan {mode} tx {tx}: A2 feeds D1 until tx 3; flags={row['flags']}")
        for name, scenario, results in scenarios:
            db = Path(temp, name + ".db")
            replay = {**scenario, "steps": [dict(cells=[], targets=[Z]) for _ in results]}
            for mode, src in [("record", scenario), ("replay", replay)]:
                for tx, (row, (chosen, dormant, value)) in enumerate(
                        zip(run(exe, src, mode, db), results, strict=True), 1):
                    label = f"{name}, {mode} tx {tx}"
                    confirmed_cycle = any(f["kind"] == "CircularReference" and list(Z) in f["cells"]
                                          and "certainty" not in f for f in json.loads(row["flags"]))
                    if (dormant == Z and confirmed_cycle or
                            chosen == Z and isinstance(row["proofs"][0], str) and not confirmed_cycle):
                        errors.append(f"{label}: incorrect confirmed cycle {confirmed_cycle}")
                    try:
                        check_trace(label, row, chosen, dormant, value)
                    except AssertionError as e:
                        errors.append(str(e))
    print(f"Metadata {args.profile}: 9 upstream value controls; 18 live/replay checkpoints")
    check(not errors, "\n".join(errors))


if __name__ == "__main__":
    main()
