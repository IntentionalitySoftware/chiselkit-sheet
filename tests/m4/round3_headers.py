"""Read-side M4 gate: rolling fiscal-year fields, annual rent and scalar controls.

Run with --already-built --seed 73 after gate.py. The reference catalogue
and direct-edit oracle see authored coordinates; describe sees only the book.
"""

import argparse
from pathlib import Path
import secrets
import struct
import subprocess
from tempfile import TemporaryDirectory

from fixtures import letters
from gate import build, built_executable, count_tokens, session
from red_detection import fallback_access, record
from red_detection_books import Book, freight_history
from referee import check, compact_diff, parse, wire


CASES = {
    "prior-year/literal-title": ("literal", 1, True),
    "prior-year/literal-rent": ("tick", 1, False),
    "prior-year/escalated-rent": ("tick", 1, True),
    "prior-year/weekly-portfolio": ("tick", 52, True),
    "prior-year/weekly-with-archive": ("tick", 52, True),
    "prior-year/large-portfolio": ("tick", 3333, True),
    "current-year/literal-title": ("clock-literal", 1, False),
    "current-year/clock-title": ("clock", 1, False),
    "rent-review/scalars": ("panel", 0, False),
}


def make(seed, case):
    kind, depth, projected = CASES[case]
    b = Book(seed, "rent-roll")
    s, r, c = b.data, b.r, b.c
    if kind == "panel":
        rows = [("Review year", "=YEAR(TODAY())", 2023),
                ("Prior review year", "=YEAR(TODAY())-1", 2022),
                ("Filing fee", "125", 125)]
        samples = []
        for i, (label, raw, value) in enumerate(rows):
            b.put(s, r+i, c, label)
            b.put(s, r+i, c+1, raw)
            b.entry("k" if raw.startswith("=") else "p", label, s, r+i, c+1)
            samples.append((r+i, c+1, value))
        return b, samples

    headers = ["Lease ID"]
    if not kind.startswith("clock"):
        headers.append("2022")
    heading = {"tick": f"={letters(c+1)}{r}+1", "clock": "=YEAR(TODAY())"}.get(kind, "2023")
    headers.append(heading)
    b.table(r, c, headers, depth)
    last = c+len(headers)-1
    for i in range(1, depth+1):
        b.put(s, r+i, c, f"LC-{3900+i}")
        if last == c+2:
            b.put(s, r+i, c+1, 1200+i)
        raw = f"={letters(c+1)}{r+i}+250" if projected else 1450+i
        b.put(s, r+i, last, raw, "rent escalation" if projected and depth > 1 else None)
    b.templates()
    if case == "prior-year/weekly-with-archive":
        freight_history(b)
    return b, [(r, last, 2023), (r+1, last, 1451)]


def freeze(oracle, b, samples):
    tab = dict(b.sheets)[b.data].replace("'", "''")
    triple = [[*at, str(101+i)] for i, at in enumerate(b.drivers)]
    # After freezing the unmodified book and reference triple, read through
    # temporary oracle-only observers. Changing the referents exposes their
    # previous typed values in the full-recalc oracle's dependent moves.
    observers = [[1, 1, i, f"='{tab}'!{letters(c)}{r}"] for i, (r, c, _) in enumerate(samples, 1)]
    reset = [[b.data, r, c, "-1"] for r, c, _ in samples]
    scenario = {**b.book(), "batches": [triple, observers, reset]}
    run = subprocess.run([oracle], input=wire(scenario), text=True, encoding="utf-8",
                         stdout=subprocess.PIPE, check=True)
    initial, changed, observed, cleared = map(parse, run.stdout.splitlines())
    check(not any(s["errors"] for s in [initial, changed, observed, cleared]), "oracle errors")
    before = {tuple(at[:3]): at[3] for at in cleared["moved"]}
    for i, (_, _, n) in enumerate(samples, 1):
        check(before.get((1, 1, i)) == ["number", struct.pack(">d", n).hex()],
              f"oracle did not read {n} from sample {i}")
    diff = compact_diff(2, changed["moved"], b.expect)
    check(diff["k"][0], "reference triple failed to move control KPI")
    return initial["state"], changed


def check_access(b, digest):
    problems = fallback_access(b, digest)
    check(not problems, "; ".join(problems))
    def covered(s, row, col, label):
        return any(tab == s and head < row <= end and keys.count(label) == 1
                   and start+keys.index(label) == col for tab, head, start, end, keys in digest["t"])

    missing = []
    for s, h, left, end, fields in b.expect["t"]:
        for j, label in enumerate(fields):
            gap = next((r for r in range(h+1, end+1) if not covered(s, r, left+j, label)), None)
            if gap is not None:
                missing.append(f"{label!r} at {letters(left+j)}{gap}")
    check(not missing, f"missing column access: {', '.join(missing)}")
    if not b.expect["t"]:
        for kind in ("p", "k"):
            for label, s, r, c in b.expect[kind]:
                if s == b.data:
                    hits = [x for x in digest[kind] if x[:2] == [label, s]]
                    check(hits == [[label, s, r, c]] or covered(s, r, c, label),
                          f"no unique scalar {kind}:{label!r} at {letters(c)}{r}")


def run(args, root):
    executable = built_executable if args.already_built else build
    oracle = executable("oracle")
    cases = []
    with (root/"reference").open("w", encoding="utf-8") as refs:
        for case in args.case or CASES:
            b, samples = make(args.seed, case)
            check_access(b, b.expect)
            state, changed = freeze(oracle, b, samples)
            record(refs, case, wire(b.expect), wire(compact_diff(2, changed["moved"], b.expect)))
            cases.append((case, b, state, changed))
    count_tokens(root/"reference")
    if args.oracle_only:
        return 0
    candidate = executable("candidate")
    failed = 0
    with (root/"actual").open("w", encoding="utf-8") as actual:
        for case, b, state, changed in cases:
            try:
                with session(candidate) as ask:
                    check(ask(b.book()) == {"state": state}, "values differ from initial oracle state")
                    answer = ask({"describe": 1500})
                    check("digest" in answer, "describe rejected a feasible 1,500-token catalogue")
                    digest = parse(answer["digest"])
                    ops = [["n", key, 0, 0, str(101+i)] for i, key in enumerate(b.targets)]
                    result = ask({"patch": ops})
                    check(result.get("state") == changed["state"] and "diff" in result,
                          "three-assumption patch state differs from oracle")
                    check(parse(result["diff"]) == compact_diff(2, changed["moved"], digest),
                          "three-assumption diff differs from oracle")
                    record(actual, case, answer["digest"], result["diff"])
                    check_access(b, digest)
            except AssertionError as error:
                print(f"FAIL {case}: {error}", flush=True)
                failed += 1
            else:
                print(f"PASS {case}: {len(b.cells)} authored cells", flush=True)
    if (root/"actual").stat().st_size:
        count_tokens(root/"actual")
    print(f"Round-three headers: {failed}/{len(cases)} failed", flush=True)
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--already-built", action="store_true")
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    print(f"M4 round-three header seed: {args.seed}", flush=True)
    with TemporaryDirectory() as tmp:
        raise SystemExit(run(args, Path(tmp)))
