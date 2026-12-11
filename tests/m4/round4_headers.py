"""Can a reader locate the authored fields on a rate card or shift log?

python3 -B tests/m4/round4_headers.py --seed 73 [--case rate/named-year]
"""

import argparse
from collections import Counter
import hashlib
import random
import secrets
import struct

from fixtures import letters
from gate import PROFILE, TARGET, build, built_executable, session
from red_detection import counter, snapshots
from referee import budget_error, check, parse, wire


CASES = ("rate/literal-year", "rate/named-year", "rate/linked-year",
         "rate/current-year", "shift/separate-total", "shift/adjacent-total")


def fixture(case, seed):
    rng = random.Random(seed)
    sheet = rng.randint(10, 900)
    top, left = rng.randint(2, 20), rng.randint(1, 9)
    cells, fields = {}, {}
    book = {"sheets": [[1, "Sheet1"], [sheet, "Annual rates" if case.startswith("rate/") else
                                        "Shift log"]], "names": []}

    def put(s, r, c, raw, value):
        tag = (["text", value] if isinstance(value, str)
               else ["number", struct.pack(">d", value).hex()])
        cells[s, r, c] = [str(raw), tag]

    if case.startswith("rate/"):
        put(1, 2, 1, "Rate year", "Rate year")
        put(1, 2, 2, 2023, 2023)
        book["names"] = [["RateYear", "Sheet1!$B$2"]]
        year = {"rate/named-year": "=RateYear", "rate/linked-year": "=Sheet1!$B$2",
                "rate/current-year": "=YEAR(TODAY())"}.get(case, "2023")
        headers = [("Service", "Service"), (year, 2023)]
        record = [("Site visit", "Site visit"), ("=47.25*2", 94.5)]
    else:
        r = top
        top += 1 if case == "shift/adjacent-total" else 2
        hours = letters(left+1)
        put(sheet, r, left, "Total hours", "Total hours")
        put(sheet, r, left+1, f"=SUM({hours}{top+1}:{hours}{top+1})", 7.25)
        fields[sheet, r, left+1] = ("Total hours",)
        headers = [("Worker", "Worker"), ("Hours worked", "Hours worked")]
        record = [("M. Ortiz", "M. Ortiz"), ("7.25", 7.25)]

    for j, ((heading, title), (raw, value)) in enumerate(zip(headers, record, strict=True)):
        c = left+j
        put(sheet, top, c, heading, title)
        put(sheet, top+1, c, raw, value)
        fields[sheet, top, c] = (heading,)
        line = record[0][1]
        fields[sheet, top+1, c] = (heading, f"{line} / {heading}", line)
    book["cells"] = [[*at, raw] for at, (raw, _) in sorted(cells.items())]
    commitment = hashlib.sha256()
    for at, (raw, tag) in sorted(cells.items()):
        commitment.update((wire([*at, raw, tag])+"\n").encode())
    return book, fields, commitment.hexdigest()


def unreachable(digest, book, fields):
    check(set(digest) == set("snpktf") and sorted(digest["s"]) == sorted(book["sheets"])
          and sorted(digest["n"]) == sorted(book["names"]), "wrong catalogue schema")
    multiplicity = Counter((kind, s, label) for kind in ("p", "k")
                           for label, s, _, _ in digest[kind])
    authored = {(s, r, c): raw for s, r, c, raw in book["cells"]}
    missing = []
    for (s, r, c), labels in fields.items():
        qualified = {*labels, *(f"{label} @{letters(c)}{r}" for label in labels)}
        scalar = any((sid, row, col) == (s, r, c) and key in qualified
                     and multiplicity[kind, sid, key] == 1 for kind in ("p", "k")
                     for key, sid, row, col in digest[kind])
        table = any(sid == s and h <= r <= end and 0 <= c-left < len(heads)
                    and heads[c-left] in labels and heads[c-left] == authored.get((s, h, c))
                    and heads.count(heads[c-left]) == 1
                    for sid, h, left, end, heads in digest["t"])
        if not (scalar or table):
            missing.append(f"{letters(c)}{r} under {labels[0]!r}")
    return missing


def run(args):
    exe = built_executable if args.already_built else build
    oracle = exe("oracle")
    frozen = []
    for case in args.case or CASES:
        book, fields, expected = fixture(case, args.seed)
        initial, = snapshots(oracle, book, [])
        check(initial["state"] == expected, f"{case}: upstream disagrees with authored values")
        frozen.append((case, book, fields, expected))
    print(f"Upstream: exact typed values confirmed for {len(frozen)} books", flush=True)
    if args.oracle_only:
        return 0
    candidate = exe("candidate")
    failures = 0
    with session(TARGET/PROFILE/"m4-token-count" if args.already_built else counter()) as count:
        for case, book, fields, expected in frozen:
            try:
                with session(candidate) as ask:
                    check(ask(book) == {"state": expected}, "candidate differs from upstream")
                    budget = 1500
                    response = ask({"describe": budget, "detail": True})
                    if "error" in response:
                        budget_error(response, budget)
                        budget = parse(response["detail"])["required"]
                        print(f"ADVISORY {case}: requires {budget} tokens")
                        response = ask({"describe": budget})
                    check("digest" in response, f"no catalogue at budget {budget}")
                    n = count(response["digest"])
                    check(0 < n <= budget, f"{n} tokens exceeds request {budget}")
                    missing = unreachable(parse(response["digest"]), book, fields)
                    check(not missing, f"{n} tokens, no read route: {', '.join(missing)}")
                print(f"PASS {case}: {n} tokens")
            except (AssertionError, ValueError, KeyError) as error:
                failures += 1
                print(f"FAIL {case}: {error}", flush=True)
    print(f"Round-four headers: {failures}/{len(frozen)} failed")
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--already-built", action="store_true")
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    print(f"M4 round-four header seed: {args.seed}", flush=True)
    raise SystemExit(run(args))
