"""Compare query schedules to the pristine oracle and to an always-queried book."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from gate import build, check, run
from redteam_lineage import case, cases, differences, freeze, obs, step


def histories():
    for name, data in cases():
        if name in {"reject-clear-restore", "switch-spill-anchors", "retarget-defined-names",
                    "structural-scc-without-circ"}:
            yield name, data
    a, c, d = (1, 1, 1), (1, 1, 3), (1, 1, 4)
    b2, c2 = (1, 2, 2), (1, 2, 3)
    rejected = [(b2, ""), (c, "=SEQUENCE(2)"), ((91, 1, 1), "1")]
    yield case("spill-reject-reassign",
               step([(a, "2"), (c2, ""), (b2, "=SEQUENCE(1,A1)"), (d, "=C2")],
                    [obs(d, 2, c2), obs(c2, 2, b2)], rejected=rejected),
               step([(a, "1")], [obs(c2, None, tx=1)], rejected=rejected),
               step([(c, "=SEQUENCE(2)")], [obs(c2, 2, c)], rejected=rejected),
               step([(c, ""), (a, "2")], [obs(c2, 2, b2)], rejected=rejected),
               step([(a, "1")], [obs(d, 0, c2), obs(c2, None, tx=1)], rejected=rejected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["debug", "release"], required=True)
    profile = parser.parse_args().profile
    oracle = build(profile, "oracle")
    frozen = [(name, s, freeze(name, oracle, s, controls)) for name, (s, controls) in histories()]
    candidate = build(profile, "candidate")
    comparisons = 0
    with TemporaryDirectory() as tmp:
        for name, scenario, expected in frozen:
            def checked(rows, schedule, reference=None):
                nonlocal comparisons
                for i, (q, row, want) in enumerate(zip(schedule, rows, expected, strict=True)):
                    if q == "-":
                        check(row is None, f"{name} {schedule}: unexpected query at {i+1}")
                        continue
                    errors = list(differences([row], [want]))
                    check(not errors, f"{name} {schedule} tx {i+1}: {errors}")
                    if reference is not None:
                        check(all(row[k] == reference[i][k] for k in ("proofs", "flags")),
                              f"{name} {schedule} tx {i+1}: schedule changed canonical bytes")
                    comparisons += 1

            n = len(expected)
            eager = run(candidate, scenario)
            checked(eager, "t" * n)
            replay = {**scenario, "steps": [dict(cells=[], targets=s["targets"]) for s in scenario["steps"]]}
            schedules = {"w" * n, "i" * n, "w" + "-" * (n-2) + "i"}
            schedules.update("-" * i + first + "-" * (n-i-1) for first in "ti" for i in range(n))
            for schedule in sorted(schedules):
                db = Path(tmp, f"{name}-{schedule}.sqlite")
                for mode, src in [("record", scenario), ("replay", replay)]:
                    checked(run(candidate, src, mode, db, schedule), schedule, eager)
    print(f"M3 lazy {profile}: {len(frozen)} histories, {comparisons} exact checkpoints")


if __name__ == "__main__":
    main()
