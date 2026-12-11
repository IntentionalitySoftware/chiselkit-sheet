"""Seeded, independently labelled M4 detection and wire-addressability campaign.

Run: python3 -B tests/m4/red_detection.py --seed 73 [--family spill_ledger]
The candidate sees only sheets, names, authored cells, budgets and semantic ops.
No output from its detector is used to derive a label or physical address.
"""

import argparse
from collections import Counter
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory

from gate import build, built_executable, count_tokens, session
from red_detection_books import FAMILIES, make
from referee import check, compact_diff, parse, wire


def plans(b):
    """Keep name, param, KPI and table probes in separate batches: a later
    write to the same physical cell must never mask a misrouted earlier key."""
    by_sheet = dict(b.sheets)
    batches = []
    rows = []
    for i, at in enumerate(b.drivers):
        name, = [n for n, address in b.targets.items() if address == at]
        rows.append((["n", name, 0, 0], at, str(101+i)))
    batches.append(("triple", rows))
    rows = [(["n", name, 0, 0], at, str(1280+i)) for i, (name, at) in enumerate(b.targets.items())]
    batches.append(("n", rows))
    for kind in ("p", "k"):
        rows = [([kind, by_sheet[s], label], (s, r, c), str(6710+i))
                for i, (label, s, r, c) in enumerate(b.expect[kind])]
        batches.append((kind, rows))
    rows = []
    for ordinal, (s, r, c, end, headers) in enumerate(b.expect["t"]):
        for row in range(r+1, end+1):
            for j, header in enumerate(headers):
                rows.append((["t", ordinal, header, row-r-1], (s, row, c+j),
                             str(90003+len(rows))))
    if rows:
        batches.append(("t", rows))
    return batches


def freeze(oracle, b, batches):
    direct = [[[*at, raw] for _, at, raw in rows] for _, rows in batches]
    result = subprocess.run([oracle], input=wire({**b.book(), "batches": direct}),
                            text=True, encoding="utf-8", stdout=subprocess.PIPE, check=True)
    snaps = [parse(s) for s in result.stdout.splitlines()]
    check(len(snaps) == 1+len(batches), "oracle snapshot count")
    check(not any(s["errors"] for s in snaps), "oracle error in authored/edited book")
    check(tuple(b.expect["k"][0][1:]) in {tuple(x[:3]) for x in snaps[1]["moved"]},
          "oracle triple failed to move budget KPI")
    return snaps


def tiling(b, rects):
    covered = set()
    for rect in rects:
        check(isinstance(rect, list) and len(rect) == 6, f"invalid template {rect}")
        s, r, c, end_r, end_c, anchor = rect
        check(all(type(v) is int for v in rect[:5]), "template coordinate not integer")
        area = (end_r-r+1)*(end_c-c+1)
        check(end_r >= r and end_c >= c and 2 <= area <= len(b.groups),
              f"invalid template bounds {rect}")
        group = b.groups.get((s, r, c))
        check(group is not None and b.cells[s, r, c] == anchor, f"wrong template anchor {rect}")
        for row in range(r, end_r+1):
            for col in range(c, end_c+1):
                at = (s, row, col)
                check(b.groups.get(at) == group and at not in covered,
                      f"template double-covers a cell, crosses a hole or changes copy class at {at}")
                covered.add(at)
    missing = b.groups.keys()-covered
    check(not missing, f"unrepresented shared formulas: {sorted(missing)[:3]}")


def differences(b, digest, family):
    problems = []
    check(isinstance(digest, dict) and digest.keys() == b.expect.keys(), "digest keys")
    for kind, expected in b.expect.items():
        check(isinstance(digest[kind], list), f"{kind} is not an array")
        if kind == "f" and family in ("template_hole", "penultimate_override", "centre_quote"):
            try:
                tiling(b, digest[kind])
            except AssertionError as err:
                problems.append(str(err))
            continue
        want, got = (Counter(map(wire, x)) for x in (expected, digest[kind]))
        if want != got:
            missing, extra = want-got, got-want
            problems.append(f"{kind}: missing {missing.total()} {list(missing)[:1]}; "
                            f"extra {extra.total()} {list(extra)[:1]}")
    return problems


def semantic(b, digest, rows):
    ops = []
    for key, _, raw in rows:
        if key[0] == "t":
            _, ordinal, header, offset = key
            tab, _, _, _, heads = b.expect["t"][ordinal]
            choices = [i for i, table in enumerate(digest["t"])
                       if table[0] == tab and table[-1] == heads]
            check(len(choices) == 1, f"cannot address {heads[:3]} on {tab}")
            key = ["t", choices[0], header, offset]
        ops.append([*key, raw])
    return ops


def record(file, case, digest, diff):
    for kind, text in [("digest", digest), ("triple", diff)]:
        print(wire([case, kind, text]), file=file)


def compare(case, family, b, batches, snaps, candidate, actual):
    problems = []
    with session(candidate) as ask:
        check(ask(b.book()) == {"state": snaps[0]["state"]}, "initial state differs from oracle")
        answer = ask({"describe": 1500})
        check("digest" in answer, "1500-token describe rejected feasible reference")
        text = answer["digest"]
        digest = parse(text)
        problems.extend(differences(b, digest, family))
        check(ask({"describe": 1}) == {"error": True}, "tiny budget accepted")
        check(ask({"describe": 1500}) == answer, "unstable describe")
        for i, ((kind, rows), snap) in enumerate(zip(batches, snaps[1:], strict=True), 2):
            try:
                result = ask({"patch": semantic(b, digest, rows)})
                check("diff" in result, f"{kind} valid key(s) rejected")
                if kind == "triple":
                    record(actual, case, text, result["diff"])
                check(result["state"] == snap["state"], f"{kind}: wrong whole-book state")
                expected = compact_diff(i, snap["moved"], digest)
                actual_diff = parse(result["diff"])
                check(isinstance(actual_diff, dict) and actual_diff.keys() == expected.keys()
                      and all(wire(actual_diff[k]) == wire(v) for k, v in expected.items()),
                      f"{kind}: wrong scoped diff")
            except AssertionError as err:
                problems.append(str(err))
                break
    return problems


def run(args, root):
    executable = built_executable if args.already_built else build
    oracle = executable("oracle")
    cases = []
    with (root/"reference").open("w", encoding="utf-8") as refs:
        for seed in range(args.seed, args.seed+args.variants):
            for family in args.family or FAMILIES:
                b = make(seed, family, args.small)
                case = f"{family}@{seed}"
                batches = plans(b)
                snaps = freeze(oracle, b, batches)
                tiling(b, b.expect["f"])
                record(refs, case, wire(b.expect), wire(compact_diff(2, snaps[1]["moved"], b.expect)))
                cases.append((case, family, seed, snaps))
    count_tokens(root/"reference")
    print(f"Reference: {len(cases)} error-free oracle books and feasible wires", flush=True)
    if args.oracle_only:
        return 0
    candidate = executable("candidate")
    failed = 0
    with (root/"candidate").open("w", encoding="utf-8") as actual:
        for case, family, seed, snaps in cases:
            b = make(seed, family, args.small)
            try:
                issues = compare(case, family, b, plans(b), snaps, candidate, actual)
            except AssertionError as err:
                issues = [str(err)]
            if issues:
                failed += 1
            print(f"{case}: {'; '.join(issues) if issues else 'OK'}", flush=True)
    if (root/"candidate").stat().st_size:
        count_tokens(root/"candidate")
    print(f"Detection: {failed}/{len(cases)} books failed", flush=True)
    return int(failed != 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    parser.add_argument("--variants", type=int, default=1)
    parser.add_argument("--family", choices=FAMILIES, action="append")
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--already-built", action="store_true",
                        help="reuse the binaries just built by the M4 gate in this profile")
    parser.add_argument("--small", action="store_true",
                        help="omit the unrelated historical ledger for a short reproducer")
    args = parser.parse_args()
    if args.variants < 1:
        parser.error("--variants must be positive")
    print(f"M4 detection seed: {args.seed}", flush=True)
    with TemporaryDirectory() as tmp:
        raise SystemExit(run(args, Path(tmp)))
