"""M3 lineage regressions. Freeze pristine controls before running either candidate."""

import argparse
import json
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from claims import exact_difference
from gate import build, check, run, wire
from integrity import CYCLE, ORPHAN, expected_flags
from lineage import proofs


def step(writes, observations, *, rejected=(), flags=None):
    edits = [[*addr, raw] for addr, raw in writes]
    query = dict(cells=edits, targets=[addr for addr, *_ in observations])
    if rejected:
        query["rejected_after"] = [[*addr, raw] for addr, raw in rejected]
    return query, observations, flags


def case(name, *steps, names=(), sheets=((1, "Sheet1"),)):
    return name, (dict(sheets=sheets, names=names, steps=[s for s, _, _ in steps]),
                  [(obs, flags) for _, obs, flags in steps])


def obs(addr, value, *reads, tx=None):
    return addr, value, sorted(reads), tx


def flag(kind, *cells):
    return dict(kind=kind, cells=[list(a) for a in sorted(cells)])


def cases():
    a, b, c, d, e, f = [(1, 1, col) for col in range(1, 7)]
    a2, b2, b3, c2, c3 = (1, 2, 1), (1, 2, 2), (1, 3, 2), (1, 2, 3), (1, 3, 3)
    z, z2 = (19, 1, 1), (19, 2, 1)

    yield case("indirect-text-and-sheet-case",
               step([(a, "'=Data!A1"), (b, "=INDIRECT(A1)"), (c, "=data!A1"),
                     (d, "=Data!A1"), (z, "17"), (z2, "17")],
                    [obs(b, "#REF!", a), obs(c, "#REF!"), obs(d, 17, z)]),
               step([(a, "data!a1")], [obs(b, 17, a, z)]),
               step([(a, "'=Data!A2")], [obs(b, "#REF!", a)]),
               step([(a, "dAtA!$A$2")], [obs(b, 17, a, z2)]),
               sheets=((1, "Sheet1"), (19, "Data")))

    yield case("offset-parser-and-extent",
               step([(a, "=SUM($B$2:OFFSET(B1,1,1))"), (d, "=A1"),
                     (e, "=SUM(B2:OFFSET(B2,0,0,2,2))"),
                     (f, "=SUM(OFFSET(B2,0,0,0.5,0.5))"), (b2, "3"), (c3, "4")],
                    [obs(a, "#ERROR!"), obs(d, "#ERROR!", a),
                     obs(e, "#VALUE!", b2, b3, c2, c3), obs(f, 3, b2)]),
               step([(e, "=SUM(B2:OFFSET(B1,1,1))")], [obs(e, 3, b2, c2)]))

    yield case("sum-unary-plus",
               step([(a, "=SUM(+B2)"), (b2, "TRUE"), (b3, "9")], [obs(a, 0, b2)],
                    flags=[flag(ORPHAN, b3)]),
               step([(a, "=SUM(-B2)")], [obs(a, -1, b2)], flags=[]))

    yield case("retarget-defined-names",
               step([(a, "0"), (b, "Data!A1"), (z, "17"), (z2, "17"),
                     (d, "=SUM(Moving)"), (e, "=SUM(LookupArea)")],
                    [obs(d, 17, a, z), obs(e, 17, b, z)]),
               step([(a, "1"), (b, "data!a2")],
                    [obs(d, 17, a, z2), obs(e, 17, b, z2)]),
               step([(z, "31"), (z2, "19")], [obs(d, 19, a, z2), obs(e, 19, b, z2)]),
               step([(a, "0"), (b, "missing!A1")], [obs(d, 31, a, z), obs(e, "#REF!", b)]),
               sheets=((1, "Sheet1"), (19, "Data")),
               names=(("Moving", "OFFSET(Data!$A$1,Sheet1!$A$1,0)"),
                      ("LookupArea", "INDIRECT(Sheet1!$B$1)")))

    yield case("reject-clear-restore",
               step([(a, "7"), (b, "=A1"), (c, "")],
                    [obs(a, 7, tx=1), obs(b, 7, a), obs(c, None, tx=1), obs(d, None)],
                    rejected=[(a, "99"), (b, "7"), (c, "33"), (d, "9"), ((77, 1, 1), "")],
                    flags=[]),
               step([(c, ""), (a, ""), (a, "7")],
                    [obs(a, 7, tx=2), obs(b, 7, a), obs(c, None, tx=2), obs(d, None)],
                    rejected=[(a, ""), (c, "5"), ((1, 0, 2), "0")], flags=[]),
               step([(b, "=A1+1")],
                    [obs(a, 7, tx=2), obs(b, 8, a), obs(c, None, tx=2), obs(d, None)],
                    flags=[]))

    yield case("switch-spill-anchors",
               step([(a, "2"), (c2, ""), (b2, "=SEQUENCE(1,A1)"), (d, "=C2")],
                    [obs(d, 2, c2), obs(c2, 2, b2), obs(b2, 1, a)]),
               step([(a, "1")], [obs(d, 0, c2), obs(c2, None, tx=1), obs(b2, 1, a)]),
               step([(c, "=SEQUENCE(2)")], [obs(d, 2, c2), obs(c2, 2, c), obs(c, 1)]),
               step([(c, ""), (a, "2")], [obs(d, 2, c2), obs(c2, 2, b2), obs(c, None, tx=4)]),
               step([(b2, "")], [obs(d, 0, c2), obs(c2, None, tx=1), obs(b2, None, tx=5)]))

    yield case("structural-scc-without-circ",
               step([(a, "=SUM(#DIV/0!,B1)"), (b, "=A1"), (c, "=A1"), (d, "=#CIRC!")],
                    [obs(a, "#DIV/0!", b), obs(b, "#DIV/0!", a), obs(c, "#DIV/0!", a),
                     obs(d, "#CIRC!")], flags=[flag(CYCLE, a, b)]),
               step([(b, "=2")], [obs(a, "#DIV/0!", b), obs(c, "#DIV/0!", a)], flags=[]))

    yield case("error-predicate-no-scc",
               step([(a, "=IF(0^0,A1,17)")], [obs(a, "#NUM!")], flags=[]),
               step([(a, "=IF(0^1,A1,17)")], [obs(a, 17)], flags=[]))

    yield case("sum-predicate-and-orphan",
               step([(a, "1"), (a2, "9"), (b, "7"), (c, "2"), (d, "=IF(SUM(A1)>0,B1,C1)")],
                    [obs(d, 7, a, b)], flags=[flag(ORPHAN, a2)]),
               step([(a, "0")], [obs(d, 2, a, c)], flags=[flag(ORPHAN, a2)]))

    yield case("sum-offset-selector",
               step([(a, "1"), (b2, "8"), (b3, "8"), (d, "=SUM(OFFSET(B1,SUM(A1),0))")],
                    [obs(d, 8, a, b2)], flags=[flag(ORPHAN, b3)]),
               step([(a, "2")], [obs(d, 8, a, b3)], flags=[flag(ORPHAN, b2)]))

    yield case("sum-indirect-selector",
               step([(a, "1"), (b, "7"), (b2, "7"), (d, '=INDIRECT("B"&SUM(A1))')],
                    [obs(d, 7, a, b)], flags=[]),
               step([(a, "2")], [obs(d, 7, a, b2)], flags=[]))


def tag(v):
    return (["blank"] if v is None else ["number", struct.pack(">d", v).hex()]
            if isinstance(v, int) else ["error", v])


def freeze(name, exe, scenario, controls):
    snaps = run(exe, scenario)
    ps, fs = proofs(scenario, snaps), expected_flags(scenario, snaps)
    for i, ((observations, flags), step_proofs, step_flags) in enumerate(zip(controls, ps, fs, strict=True), 1):
        if flags is not None:
            check(flags == step_flags, f"{name} tx {i}: labeled flags {flags} != referee {step_flags}")
        for p, (addr, v, reads, tx) in zip(step_proofs, observations, strict=True):
            n = next(n for n in p["nodes"] if n["cell"] == list(addr))
            actual = n["value"], n["reads"], n["last_tx"]
            want = tag(v), list(map(list, reads)), tx
            check(actual == want, f"{name} tx {i} {addr}: oracle/referee {actual} != labels {want}")
    return [(list(map(wire, step_proofs)), wire(flags)) for step_proofs, flags in zip(ps, fs, strict=True)]


def differences(rows, expected):
    for i, (row, (ps, fs)) in enumerate(zip(rows, expected, strict=True), 1):
        if row["flags"] != fs:
            yield f"tx {i} flags: {row['flags']} != {fs}"
        for actual, want in zip(row["proofs"], ps, strict=True):
            if error := exact_difference(actual, want):
                yield f"tx {i} target {json.loads(want)['target']}: {error}"


def main():
    histories = dict(cases())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", nargs="+", choices=["debug", "release"], default=["debug", "release"])
    parser.add_argument("--case", choices=histories, action="append")
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    names = args.case or histories.keys()
    frozen = {}
    for profile in args.profile:
        oracle = build(profile, "oracle")
        for name in names:
            frozen[profile, name] = freeze(name, oracle, *histories[name])
        print(f"M3 lineage {profile}: {len(names)} oracle histories match hand labels", flush=True)
    if args.oracle_only:
        return
    failures = 0
    with TemporaryDirectory() as tmp:
        for profile in args.profile:
            candidate = build(profile, "candidate")
            for name in names:
                scenario, _ = histories[name]
                db = Path(tmp, f"{profile}-{name}.sqlite")
                replay = {**scenario, "steps": [dict(cells=[], targets=s["targets"]) for s in scenario["steps"]]}
                for mode, src in [("record", scenario), ("replay", replay)]:
                    try:
                        rows = run(candidate, src, mode, db)
                        errors = list(differences(rows, frozen[profile, name]))
                    except subprocess.CalledProcessError as e:
                        errors = [str(e)]
                    failures += bool(errors)
                    print(f"{profile} {name} {mode}: " + ("; ".join(errors) if errors else "OK"), flush=True)
    check(not failures, f"M3 lineage: {failures} failing case/profile/mode comparisons")


if __name__ == "__main__":
    main()
