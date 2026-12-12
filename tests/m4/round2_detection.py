"""Seeded M4 round-two detection. See round2_detection.md for scope and reruns."""

import argparse
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from gate import build, built_executable, count_tokens, session
from red_detection import compare, freeze, plans, record_replays, semantic, tiling
from referee import check, compact_diff, parse
from round2_detection_books import FAMILIES, SCOPE, make


def footnote_edit(b):
    s, r, c = b.note
    ordinal, table = next((i, t) for i, t in enumerate(b.expect["t"]) if t[0] == s)
    _, h, left, last, headers = table
    assert c == left and last < r
    return [(["t", ordinal, headers[0], r-h-1], b.note, "RC-999999")]


def footnote_check(b, exe, trio, snaps):
    with session(exe) as ask:
        check(ask(b.book()) == {"state": snaps[0]["state"]}, "footnote probe: load")
        answer = ask({"describe": 1500})
        check("digest" in answer, "footnote probe: no issued handles")
        digest = parse(answer["digest"])
        result = ask({"patch": semantic(b, digest, trio)})
        check(result["state"] == snaps[1]["state"], "footnote probe: setup differs")
        edit = footnote_edit(b)
        result = ask({"patch": semantic(b, digest, edit)})
        if result == {"error": True, "state": snaps[1]["state"]}:
            noop = ask({"patch": []})
            check(noop.get("state") == snaps[1]["state"] and
                  parse(noop["diff"]) == compact_diff(3, [], digest), "footnote rejection consumed tx")
            return
        offset = edit[0][0][-1]
        check(result.get("state") != snaps[2]["state"],
              f"out-of-range t offset {offset} committed: whole book equals direct "
              f"oracle overwrite of note at {b.note} with RC-999999")
        raise AssertionError(f"out-of-range t offset {offset} did not reject atomically")


def run(args, root):
    executable = built_executable if args.already_built else build
    oracle = executable("oracle")
    cases = []
    with (root/"reference").open("w", encoding="utf-8") as refs:
        for seed in range(args.seed, args.seed+args.variants):
            for family in args.family or FAMILIES:
                case = f"{family}@{seed}"
                b = make(seed, family, args.small)
                batches = plans(b)
                snaps = freeze(oracle, b, batches)
                tiling(b, b.expect["f"])
                record_replays(refs, case, b, batches, snaps)
                note = None
                if family == "ledger_footnote":
                    note = freeze(oracle, b, [batches[0], ("direct note", footnote_edit(b))])
                    check(note[1]["state"] != note[2]["state"], "note probe must change state")
                cases.append((case, family, seed, snaps, note))
                print(f"{case}: oracle OK, {len(b.cells)} authored cells; "
                      f"{sum(len(rows) for _, rows in batches[1:])} grounded replay edits", flush=True)
    count_tokens(root/"reference")
    if args.oracle_only:
        return 0
    exe = executable("candidate")
    strict = 0
    with (root/"actual").open("w", encoding="utf-8") as actual:
        for case, family, seed, snaps, note in cases:
            b = make(seed, family, args.small)
            batches = plans(b)
            try:
                issues = compare(case, family, b, batches, snaps, exe, actual,
                                 shape_advisory=family in SCOPE)
            except AssertionError as err:
                issues = [str(err)]
            if note:
                try:
                    footnote_check(b, exe, batches[0][1], note)
                except AssertionError as err:
                    issues.append(str(err))
            strict += bool(issues)
            print(f"GATE {case}: {'; '.join(issues) if issues else 'OK'}", flush=True)
    if (root/"actual").stat().st_size:
        count_tokens(root/"actual")
    print(f"Round-two detection: {strict} failures (alternative panel/register shape advisory)", flush=True)
    return int(strict != 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    parser.add_argument("--variants", type=int, default=1)
    parser.add_argument("--family", choices=FAMILIES, action="append")
    parser.add_argument("--small", action="store_true", help="minimal records and no historical ledger")
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--already-built", action="store_true")
    args = parser.parse_args()
    if args.variants < 1:
        parser.error("--variants must be positive")
    print(f"M4 round-two detection seed: {args.seed}", flush=True)
    with TemporaryDirectory() as tmp:
        raise SystemExit(run(args, Path(tmp)))
