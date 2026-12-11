"""Price three assumptions across the current dispatch manifest and the archive."""

import argparse
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from fixtures import letters
from gate import build, built_executable, count_tokens, session
from red_detection import fallback_access, freeze, record
from red_detection_books import Book, freight_history
from referee import check, compact_diff, parse, wire


def manifest(seed, stops):
    b = Book(seed, "dispatch-manifest")
    destinations = [
        "Atlanta", "Boise", "Chicago", "Denver", "Eugene", "Fresno",
        "Houston", "Irvine", "Juneau", "Knoxville", "Lansing", "Memphis",
        "Newark", "Omaha", "Portland", "Reno", "Tucson", "Wichita",
    ]
    b.rng.shuffle(destinations)
    destinations = destinations[:stops]
    r, c = b.r, b.c
    b.table(r, c, ["Destination", "Consignment no", "Weight", "Line charge"], len(destinations))
    for i, city in enumerate(destinations, 1):
        b.put(b.data, r+i, c, city)
        b.put(b.data, r+i, c+1, 9000+i)
        b.put(b.data, r+i, c+2, b.rng.randrange(1, 10000))
        b.put(b.data, r+i, c+3, f"=BaseLoad+{letters(c+2)}{r+i}*FeeRate/UnitCost", "charge")
    freight_history(b)
    sid, head, left, end, _ = b.expect["t"][-1]
    for row in range(head+1, end+1):
        cell = (sid, row, left+4)
        b.cells[cell] = f"={letters(left+3)}{row}*FeeRate/100"
        b.groups[cell] = "historical charge"
    b.templates()
    return b


def run(seed, stops, exe, root, oracle_only=False):
    b = manifest(seed, stops)
    edits = [(["n", key, 0, 0], at, str(101+i)) for i, (key, at) in enumerate(b.targets.items())]
    snaps = freeze(exe("oracle"), b, [("triple", edits)])
    moved = snaps[1]["moved"]
    case = f"dispatch-manifest-{stops}@{seed}"
    ref = compact_diff(2, moved, b.expect)
    check(len(b.cells) >= 10000 and ref["other"][0] >= 2000, "not a broad repricing")
    with (root/"reference").open("w", encoding="utf-8") as f:
        record(f, case, wire(b.expect), wire(ref))
    count_tokens(root/"reference")
    if oracle_only:
        return
    with session(exe("candidate")) as ask:
        check(ask(b.book()) == {"state": snaps[0]["state"]}, "initial state differs")
        response = ask({"describe": 1500})
        check("digest" in response, "1500-token describe rejected a feasible catalogue")
        text = response["digest"]
        digest = parse(text)
        result = ask({"patch": [[*key, raw] for key, _, raw in edits]})
        check(result.get("state") == snaps[1]["state"], "repriced workbook differs from oracle")
        check(parse(result["diff"]) == compact_diff(2, moved, digest), "repricing diff differs")
        print(f"{case}: {len(b.cells)} cells; {len(moved)} moved; "
              f"{len(parse(result['diff'])['k'][0])} detailed KPIs vs {len(ref['k'][0])} reference",
              flush=True)
        with (root/"actual").open("w", encoding="utf-8") as f:
            record(f, case, text, result["diff"])
    count_tokens(root/"actual")
    problems = fallback_access(b, digest)
    check(not problems, "; ".join(problems))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    parser.add_argument("--stops", type=int, choices=range(2, 19), default=18)
    parser.add_argument("--already-built", action="store_true")
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        run(args.seed, args.stops, built_executable if args.already_built else build, Path(tmp),
            args.oracle_only)
