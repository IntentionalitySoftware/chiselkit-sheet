"""Compare ledger bounds and named/labelled writes to the author's actual cells."""

import argparse
import secrets

from fixtures import letters
from gate import build, built_executable, session
from red_detection import freeze
from red_detection_books import Book
from referee import check, compact_diff, parse


def receipts(b, r, c, depth):
    headers = ["Receipt number", "Pallet count"]
    b.table(r, c, headers, depth)
    for i in range(1, depth+1):
        b.put(b.data, r+i, c, f"RC-{4300+i}")
        b.put(b.data, r+i, c+1, 3*i)
    tab = dict(b.sheets)[b.data].replace("'", "''")
    area = f"'{tab}'!${letters(c)}${r+1}:${letters(c+1)}${r+depth}"
    b.expect["n"].append(["ReceiptRows", area])


def triple(b):
    return [(["n", name, 0, 0], at, str(71+i))
            for i, (name, at) in enumerate(b.targets.items()) if at in b.drivers]


def issued(b, snaps, ask):
    check(ask(b.book()) == {"state": snaps[0]["state"]}, "oracle load differs")
    return parse(ask({"describe": 1500})["digest"])


def table_index(b, digest):
    s, row, col, _, headers = b.expect["t"][0]
    matches = [i for i, (sid, r, c, _, h) in enumerate(digest["t"])
               if (sid, r, c, h) == (s, row, col, headers)]
    check(len(matches) == 1, f"missing or ambiguous receipt table: {matches}")
    return matches[0]


def footer(oracle, candidate, seed, number):
    b = Book(seed, "numeric-footnote")
    r, c = b.r, b.c
    receipts(b, r, c, 1)
    note = r+3
    b.put(b.data, note, c, "Footnote: retain signed receipts for this many years")
    if number:
        b.named(b.data, note, c+1, "RetentionYears", 7)
        b.put(b.summary, r+4, c, "Retention period in months")
        b.put(b.summary, r+4, c+1, "=12*RetentionYears")
        b.entry("k", "Retention period in months", b.summary, r+4, c+1)
    final_receipt = (b.data, r+1, c+1)
    batches = [("triple", triple(b)), ("last receipt", [(None, final_receipt, "8")])]
    snaps = freeze(oracle, b, batches)
    with session(candidate) as ask:
        digest = issued(b, snaps, ask)
        idx = table_index(b, digest)
        table = digest["t"][idx]
        result = ask({"patch": [[*key, value] for key, _, value in batches[0][1]]})
        check(result.get("state") == snaps[1]["state"], "triple differs from oracle")
        last_offset = table[3]-table[1]-1
        result = ask({"patch": [["t", idx, "Pallet count", last_offset, "8"]]})
        check("diff" in result, "last receipt update rejected")
        moved = [digest["k"][i][0] for i in parse(result["diff"])["k"][0]]
        check(result["state"] == snaps[2]["state"] and table[3] == r+1,
              f"'Pallet count' advertised through row {table[3]}; final receipt is row {r+1}, "
              f"row {note} is a retention footnote; last receipt update moved KPIs: {moved}")


def corners(oracle, candidate, seed, r, c):
    b = Book(seed, "corner-writes")
    receipts(b, r, c, 2)
    # Each kind gets its own transaction so an overlapping name or later edit
    # cannot mask a wrong earlier address in the full-state comparison.
    tab = dict(b.sheets)
    driver = b.drivers[0]
    klabel, ks, kr, kc = b.expect["k"][0]
    batches = [("triple", triple(b)),
               ("p", [(["p", tab[driver[0]], "BaseLoad"], driver, "88")]),
               ("k", [(["k", tab[ks], klabel], (ks, kr, kc), "97")])]
    for kind in ("n", "t"):
        rows = []
        for i in range(2):
            for j, header in enumerate(b.expect["t"][0][-1]):
                key = ["n", "ReceiptRows", i, j] if kind == "n" else ["t", None, header, i]
                rows.append((key, (b.data, r+1+i, c+j), str(500*len(batches)+2*i+j)))
        batches.append((kind, rows))
    snaps = freeze(oracle, b, batches)
    with session(candidate) as ask:
        digest = issued(b, snaps, ask)
        idx = table_index(b, digest)
        check(digest["t"][idx] == b.expect["t"][0], "wrong receipt extent")
        invalid = [["p", tab[ks], "BaseLoad", "9"], ["k", tab[b.data], klabel, "9"],
                   ["t", -1, "Pallet count", 0, "9"],
                   ["t", len(digest["t"]), "Pallet count", 0, "9"],
                   ["t", idx, "Missing field", 0, "9"]]
        for off in (-1, 2, 2**31, 2**64-1):
            invalid.extend([["t", idx, "Pallet count", off, "9"],
                            ["n", "ReceiptRows", off, 0, "9"],
                            ["n", "ReceiptRows", 0, off, "9"]])
        for invalid_op in invalid:
            result = ask({"patch": [["n", "BaseLoad", 0, 0, "9999"], invalid_op]})
            check(result == {"error": True, "state": snaps[0]["state"]},
                  f"invalid trailing operation did not reject atomically: {invalid_op}")
        for i, (kind, rows) in enumerate(batches, 1):
            ops = [[*(["t", idx, *key[2:]] if key[0] == "t" else key), value]
                   for key, _, value in rows]
            result = ask({"patch": ops})
            check(result.get("state") == snaps[i]["state"] and "diff" in result,
                  f"{kind} corner state differs from direct oracle edit")
            check(parse(result["diff"]) == compact_diff(i+1, snaps[i]["moved"], digest),
                  f"{kind} corner diff/transaction differs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--already-built", action="store_true")
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    args = parser.parse_args()
    exe = built_executable if args.already_built else build
    oracle, candidate = exe("oracle"), exe("candidate")
    failed = 0
    for name, test, params in [
        ("top left", corners, (1, 1)),
        ("bottom right", corners, (1_048_574, 16_383)),
        ("footnote alone", footer, (False,)),
        ("footnote with retention years", footer, (True,)),
    ]:
        try:
            test(oracle, candidate, args.seed, *params)
            print(f"PASS {name}@{args.seed}")
        except AssertionError as err:
            print(f"FAIL {name}@{args.seed}: {err}")
            failed += 1
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
