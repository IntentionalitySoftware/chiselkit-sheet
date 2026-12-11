"""Novel layouts: measure compression; still grade completeness, refusals and exact edits."""

import argparse
import random
import subprocess

from fixtures import letters
from gate import CRATES, ENV, PROFILE, PROFILE_ARGS, TARGET, build, built_executable, session
from referee import budget_error, check, compact_diff, parse, wire


def generate(seed, family, size):
    rng = random.Random(seed)
    sheets = [[1, "Sheet1"]]
    names, cells, fields, edits = [], [], [], []

    def field(s, tab, row, col, name, raw, declare):
        cells.extend([[s, row, col - 1, name], [s, row, col, raw]])
        if declare:
            names.append([name, f"{tab}!${letters(col)}${row}"])
        fields.append((name, s, row, col, declare))

    for i, name in enumerate(["ColdDatum", "WarmDatum", "ScaleDatum"]):
        field(1, "Sheet1", 2 + i * 3, 2, name, str(1 + i), True)
        edits.append([1, 2 + i * 3, 2, str(17 + i)])
    if family == "calibration-passports":
        # Each instrument has its own tab and a schema-named certified reading.
        ids = rng.sample(range(2, 5000), size)
        for i, s in enumerate(ids):
            tab = f"Instrument{i}"
            sheets.append([s, tab])
            field(s, tab, rng.randrange(3, 80), rng.randrange(2, 14),
                  f"CertifiedReading_{s}", f"=ColdDatum+WarmDatum*ScaleDatum/{i+1}", True)
    elif family == "commissioning-cards":
        # A single panel of staggered cards with unnamed, authored metric labels.
        for i in range(size):
            row = 15 + 5*i
            col = rng.randrange(2, 9)
            field(1, "Sheet1", row, col, f"Station {i} excess",
                  f"=(WarmDatum-ColdDatum)*ScaleDatum+{i}", False)
    else:
        raise ValueError(family)
    return {"sheets": sheets, "names": names, "cells": cells}, fields, edits


def check_fields(digest, book, fields):
    check(set(digest) == set("snpktf") and sorted(digest["s"]) == sorted(book["sheets"]) and
          sorted(digest["n"]) == sorted(book["names"]), "lost or invented schema entry")
    for label, s, r, c, declared in fields:
        if declared:
            continue  # Exact fixed expression checked above.
        scalar = any([label, s, r, c] in digest[k] and
                     sum(x[:2] == [label, s] for x in digest[k]) == 1 for k in ("p", "k"))
        table = any(sid == s and top < r <= bottom and 0 <= c-left < len(heads) and
                    heads[c-left] == label and heads.count(label) == 1
                    for sid, top, left, bottom, heads in digest["t"])
        check(scalar or table, f"unreachable authored field {label!r} at {(s,r,c)}")


def measure(counter, text):
    return int(subprocess.check_output([counter], input=wire(text)+"\n", text=True))


def run(seed, family, size, oracle, candidate, counter):
    book, fields, edits = generate(seed, family, size)
    scenario = wire({**book, "batches": [edits]})
    snaps = [parse(line) for line in subprocess.check_output([oracle], input=scenario,
                                                             text=True).splitlines()]
    check(len(snaps) == 2 and all(s["errors"] == 0 for s in snaps) and
          len(snaps[1]["moved"]) == size, "invalid upstream control")
    if candidate is None:
        return
    with session(candidate) as ask:
        check(ask(book) == {"state": snaps[0]["state"]}, "initial state")
        text = ask({"describe": 1_000_000})["digest"]
        digest = parse(text)
        check_fields(digest, book, fields)
        n = measure(counter, text)
        response = ask({"describe": 1500, "detail": True})
        if "digest" in response:
            digest = parse(response["digest"])
            check_fields(digest, book, fields)
            n = measure(counter, response["digest"])
            check(0 < n <= 1500, f"successful describe exceeded its request: {n}")
        ops = [["n", name, 0, 0, edit[3]]
               for (name, _), edit in zip(book["names"][:3], edits, strict=True)]
        result = ask({"patch": ops})
        check(result.get("state") == snaps[1]["state"], "lost handles or wrong patch state")
        actual, want = parse(result["diff"]), compact_diff(2, snaps[1]["moved"], digest)
        check(actual.keys() == want.keys() and all(wire(actual[k]) == wire(v) for k, v in want.items()),
              "wrong tx or moved endpoints")
        m = measure(counter, result["diff"])
        print(f"ADVISORY {family}/{size}@{seed}: digest={n}/1500 "
              f"({'refused' if 'error' in response else 'returned'}), diff={m}/200", flush=True)
        if "error" in response:
            check(n > 1500, "refused despite fitting complete wire")
            budget_error(response, 1500)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--already-built", action="store_true")
    args = parser.parse_args()
    executable = built_executable if args.already_built else build
    oracle = executable("oracle")
    candidate = None if args.oracle_only else executable("candidate")
    if candidate and not args.already_built:
        subprocess.run(["cargo", "build", *PROFILE_ARGS, "--locked", "--manifest-path",
                        CRATES/"tokens/Cargo.toml"], check=True, env=ENV)
    failures = 0
    for family in ("calibration-passports", "commissioning-cards"):
        for size in (4, 84):
            try:
                run(args.seed, family, size, oracle, candidate, TARGET/PROFILE/"m4-token-count")
            except (AssertionError, ValueError, KeyError) as e:
                print(f"FAIL {family}/{size}@{args.seed} (hard safety, not compression): {e}", flush=True)
                failures += 1
    print(f"Novel-layout sweep: {failures} hard failures; compression is advisory")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
