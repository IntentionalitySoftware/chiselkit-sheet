"""Compare ledger bounds and named/labelled writes to the author's actual cells."""

import argparse
import secrets

from fixtures import letters
from gate import build, built_executable, session
from red_detection import counter, freeze, undeclared
from red_detection_books import Book
from referee import check, compact_diff, parse, wire


def receipts(b, r, c, depth, declared=True):
    headers = ["Receipt number", "Pallet count"]
    b.table(r, c, headers, depth)
    for i in range(1, depth+1):
        b.put(b.data, r+i, c, f"RC-{4300+i}")
        b.put(b.data, r+i, c+1, 3*i)
    if declared:
        tab = dict(b.sheets)[b.data].replace("'", "''")
        area = f"'{tab}'!${letters(c)}${r+1}:${letters(c+1)}${r+depth}"
        b.expect["n"].append(["ReceiptRows", area])


def triple(b):
    return [(["n", name, 0, 0], at, str(71+i))
            for i, (name, at) in enumerate(b.targets.items()) if at in b.drivers]


def issued(b, snaps, ask, count):
    check(ask(b.book()) == {"state": snaps[0]["state"]}, "oracle load differs")
    answer = ask({"describe": 1500})
    check("digest" in answer and 0 < count(answer["digest"]) <= 1500, "receipt digest budget")
    return parse(answer["digest"])


def table_index(b, digest):
    s, row, col, _, headers = b.expect["t"][0]
    matches = [i for i, (sid, r, c, _, h) in enumerate(digest["t"])
               if (sid, r, c, h) == (s, row, col, headers)]
    check(len(matches) == 1, f"missing or ambiguous receipt table: {matches}")
    return matches[0]


def freeze_receipts(oracle, b, batches, count):
    snaps = freeze(oracle, b, batches)
    check(0 < count(wire(b.expect)) <= 1500 and
          0 < count(wire(compact_diff(2, snaps[1]["moved"], b.expect))) <= 200,
          "infeasible receipt reference")
    return snaps


def footer(oracle, candidate, count, seed, number, declared):
    b = Book(seed, "numeric-footnote")
    r, c = b.r, b.c
    receipts(b, r, c, 1, declared)
    note = r+3
    b.put(b.data, note, c, "Footnote: retain signed receipts for this many years")
    if number:
        b.named(b.data, note, c+1, "RetentionYears", 7)
        b.put(b.summary, r+4, c, "Retention period in months")
        b.put(b.summary, r+4, c+1, "=12*RetentionYears")
        b.entry("k", "Retention period in months", b.summary, r+4, c+1)
    final_receipt = (b.data, r+1, c+1)
    control = [["p", dict(b.sheets)[b.controls], "BaseLoad"], b.drivers[0], "987"]
    batches = [("triple", triple(b)), ("p", [control])]
    if number:
        batches.append(("setting", [(["n", "RetentionYears", 0, 0], (b.data, note, c+1), "10")]))
    batches.append(("last receipt", [(["n", "ReceiptRows", 0, 1], final_receipt, "8")]))
    snaps = freeze_receipts(oracle, b, batches, count)
    if candidate is None:
        return
    with session(candidate) as ask:
        digest = issued(b, snaps, ask, count)
        idx = table_index(b, digest)
        table = digest["t"][idx]
        result = ask({"patch": [[*key, value] for key, _, value in batches[0][1]]})
        state = snaps[1]["state"]
        check(result.get("state") == state and parse(result["diff"]) ==
              compact_diff(2, snaps[1]["moved"], digest), "triple differs from oracle")
        check(0 < count(result["diff"]) <= 200, "receipt three-assumption diff budget")
        prefix = [[*control[0], control[2]]]
        if number:
            check(["Retention period in months", b.summary, r+4, c+1] in digest["k"],
                  "retention KPI disappeared")
        for dr, dc in [(note-r-1, 1), (1, 1), (0, 2)] + ([] if declared else [(0, 1)]):
            bad = ["n", "ReceiptRows", dr, dc, "8"]
            check(ask({"patch": prefix+[bad]}) == {"error": True, "state": state},
                  f"undeclared member or overrun reached the receipt/retention field: {bad}")
        for i, (kind, rows) in enumerate(batches[1:], 2):
            if kind == "last receipt" and not declared:
                break
            result = ask({"patch": [[*key, raw] for key, _, raw in rows]})
            check(result.get("state") == snaps[i]["state"] and parse(result["diff"]) ==
                  compact_diff(i+1, snaps[i]["moved"], digest), f"{kind}: state/diff/tx")
    problems = []
    if table[3] != r+1:
        problems.append(f"'Pallet count' ends at {table[3]}, final receipt at {r+1}; footnote at {note}")
    with session(candidate) as ask:
        digest = issued(b, snaps, ask, count)
        idx = table_index(b, digest)
        try:
            for offset in dict.fromkeys([digest["t"][idx][3]-r-1, 0]):
                undeclared(ask, prefix+[["t", idx, "Pallet count", offset, "8"]], snaps[0]["state"])
            if number:
                undeclared(ask, prefix+[["k", dict(b.sheets)[b.summary],
                                         "Retention period in months", "8"]], snaps[0]["state"])
            unchanged = ask({"patch": []})
            check(unchanged.get("state") == snaps[0]["state"] and
                  parse(unchanged["diff"]) == compact_diff(2, [], digest), "rejection consumed tx")
        except AssertionError as e:
            problems.append(str(e))
    check(not problems, "; ".join(problems))


def corners(oracle, candidate, count, seed, r, c):
    b = Book(seed, "corner-writes")
    receipts(b, r, c, 2)
    # Each kind gets its own transaction so an overlapping name or later edit
    # cannot mask a wrong earlier address in the full-state comparison.
    tab = dict(b.sheets)
    driver = b.drivers[0]
    klabel, ks, kr, kc = b.expect["k"][0]
    tab_k = tab[ks].replace("'", "''")
    b.expect["n"].append(["ResultWindow", f"'{tab_k}'!${letters(kc)}${kr}:${letters(kc+1)}${kr}"])
    batches = [("triple", triple(b)),
               ("p", [(["p", tab[driver[0]], "BaseLoad"], driver, "88")]),
               ("KPI via n", [(["n", "ResultWindow", 0, 0], (ks, kr, kc), "97")])]
    for kind in ("n", "named column replay"):
        rows = []
        for i in range(2):
            for j in range(len(b.expect["t"][0][-1])):
                key = ["n", "ReceiptRows", i, j]
                rows.append((key, (b.data, r+1+i, c+j), str(500*len(batches)+2*i+j)))
        batches.append((kind, rows))
    snaps = freeze_receipts(oracle, b, batches, count)
    if candidate is None:
        return
    with session(candidate) as ask:
        digest = issued(b, snaps, ask, count)
        idx = table_index(b, digest)
        check(digest["t"][idx] == b.expect["t"][0], "wrong receipt extent")
        check([klabel, ks, kr, kc] in digest["k"], "missing KPI read binding")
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
            ops = [[*key, value] for key, _, value in rows]
            result = ask({"patch": ops})
            check(result.get("state") == snaps[i]["state"] and "diff" in result,
                  f"{kind} corner state differs from direct oracle edit")
            check(parse(result["diff"]) == compact_diff(i+1, snaps[i]["moved"], digest),
                  f"{kind} corner diff/transaction differs")
            if kind == "triple":
                check(0 < count(result["diff"]) <= 200, "corner three-assumption diff budget")
        for off in range(2):
            for header in b.expect["t"][0][-1]:
                undeclared(ask, [["n", "BaseLoad", 0, 0, "9999"],
                                 ["t", idx, header, off, "9"]], snaps[-1]["state"])
        unchanged = ask({"patch": []})
        check(unchanged.get("state") == snaps[-1]["state"] and
              parse(unchanged["diff"]) == compact_diff(len(batches)+2, [], digest), "rejection consumed tx")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--already-built", action="store_true")
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--seed", type=int, default=secrets.randbits(62))
    args = parser.parse_args()
    exe = built_executable if args.already_built else build
    oracle, candidate = exe("oracle"), None if args.oracle_only else exe("candidate")
    failed = 0
    cases = [
        ("top left", corners, (1, 1)),
        ("bottom right", corners, (1_048_574, 16_383)),
        *[(f"footnote retention={number} declared={declared}", footer, (number, declared))
          for number in (False, True) for declared in (False, True)],
    ]
    with session(counter()) as count:
        for name, test, params in cases:
            try:
                test(oracle, candidate, count, args.seed, *params)
                print(f"PASS {name}@{args.seed}")
            except AssertionError as err:
                print(f"FAIL {name}@{args.seed}: {err}")
                failed += 1
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
