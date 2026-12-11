"""Read-only inventory columns and fiscal statements; no novel-layout size ratchet."""

import argparse
import random

from fixtures import letters
from gate import build, built_executable, session
from red_detection import snapshots
from referee import budget_error, check, compact_diff, parse


def catalogue(ask):
    answer = ask({"describe": 1500, "detail": True})
    if "digest" not in answer:
        budget_error(answer, 1500)
        answer = ask({"describe": parse(answer["detail"])["required"]})
    return parse(answer["digest"])


def inventory(exe, oracle, rng, header="Cycle count", item="17"):
    row, col = rng.randint(1, 9), rng.randint(1, 7)
    book = {"sheets": [[1, "Sheet1"]], "names": [],
            "cells": [[1, row, col, header], [1, row+1, col, item]]}
    initial, = snapshots(oracle, book, [])
    with session(exe) as ask:
        check(ask(book) == {"state": initial["state"]}, "inventory load parity")
        digest = catalogue(ask)
        named = [entry for kind in ("p", "k") for entry in digest[kind]
                 if entry == [header, 1, row+1, col]]
        table = any(s == 1 and top == row and last >= row+1 and 0 <= col-left < len(heads)
                    and heads[col-left] == header and heads.count(header) == 1
                    for s, top, left, last, heads in digest["t"])
        check(named or table, f"no read route for {header!r} at {letters(col)}{row+1}: {digest}")


def repeated(exe, oracle, rng, qualified):
    col = rng.randint(1, 7)
    first = f"{letters(col+1)}4"
    labels = [(4, "Net"), (8, "Net")]
    if qualified:
        labels.append((12, f"Net @{first}"))
    cells = [[1, r, c, raw] for r, label in labels
             for c, raw in ((col, label), (col+1, str(10+r)))]
    book = {"sheets": [[1, "Sheet1"]], "names": [], "cells": cells}
    edits = [[1, r, col+1, str(30+r)] for r, _ in labels]
    for (row, label), edit in zip(labels, edits, strict=True):
        before, after = snapshots(oracle, book, [[edit]])
        with session(exe) as ask:
            check(ask(book) == {"state": before["state"]}, "load parity")
            digest = catalogue(ask)
            params = digest["p"]
            keys = [key for key, s, r, c in params if (s, r, c) == (1, row, col+1)
                    and label in key and sum(p[:2] == [key, 1] for p in params) == 1]
            if not keys:
                check(any(s == 1 and h < row <= end and 0 <= col+1-left < len(heads) and
                          heads[col+1-left] == label and heads.count(label) == 1
                          for s, h, left, end, heads in digest["t"]),
                      f"no unique read route for {label!r} at {letters(col+1)}{row}: {params}")
            else:
                key = keys[0]
                reply = ask({"patch": [["p", "Sheet1", key, edit[-1]]]})
                check(reply.get("state") == after["state"], f"{key!r} did not edit just its cell")
                check(parse(reply["diff"]) == compact_diff(2, after["moved"], digest),
                      f"wrong diff for {key!r}")


def dispatch_status(exe, oracle, _rng):
    book = {"sheets": [[1, "Sheet1"]], "names": [],
            "cells": [[1, 1, 1, "Status"], [1, 1, 2, "HOLD"],
                      [1, 2, 1, "Order ID"], [1, 2, 2, "Units"], [1, 2, 3, "To ship"],
                      [1, 3, 1, "BK-017"], [1, 3, 2, "4"], [1, 3, 3, '=IF(B1="HOLD",0,B3)']]}
    before, after = snapshots(oracle, book, [[[1, 1, 2, "OPEN"]]])
    check(after["moved"] == [[1, 3, 3, ["number", "0000000000000000"],
                              ["number", "4010000000000000"]]], "status must control shipment")
    with session(exe) as ask:
        check(ask(book) == {"state": before["state"]}, "dispatch load parity")
        digest = catalogue(ask)
        scalar = any(entry[1:] == [1, 1, 2] for kind in ("p", "k") for entry in digest[kind])
        table = any(s == 1 and h == 1 and 0 <= 2-left < len(heads)
                    and heads[2-left] == "HOLD" and heads.count("HOLD") == 1
                    for s, h, left, _, heads in digest["t"])
        check(scalar or table, f"dispatch status B1 drives C3 but has no read route: {digest}")


def offset_criterion(exe, oracle, _rng):
    book = {"sheets": [[1, "Sheet1"]], "names": [],
            "cells": [[1, 2, 1, "7"], [1, 2, 4, "HOLD"],
                      [1, 5, 7, '=SUMIFS(A1:A2,D1,"SHIP")']]}
    before, after = snapshots(oracle, book, [[[1, 2, 4, "SHIP"]]])
    check(after["moved"] == [[1, 5, 7, ["number", "0000000000000000"],
                              ["number", "401c000000000000"]]], "upstream must read D2")
    with session(exe) as ask:
        check(ask(book) == {"state": before["state"]}, "criterion load parity")
        digest = catalogue(ask)
        scalar = any(entry[1:] == [1, 2, 4] for kind in ("p", "k") for entry in digest[kind])
        table = any(s == 1 and top <= 2 <= bottom and 0 <= 4-left < len(heads)
                    and heads.count(heads[4-left]) == 1
                    for s, top, left, bottom, heads in digest["t"])
        check(scalar or table, f"SUMIFS reads D2 but it has no read route: {digest}")


def mapped_permit(exe, oracle, _rng):
    book = {"sheets": [[1, "Sheet1"]],
            "names": [["Permit", 'LAMBDA(addr,IF(INDIRECT(addr)="SH"&"IP",7,0))']],
            "cells": [[1, 2, 4, "HOLD"], [1, 5, 7, '=MAP({"D2"},Permit)']]}
    before, after = snapshots(oracle, book, [[[1, 2, 4, "SHIP"]]])
    check(after["moved"] == [[1, 5, 7, ["number", "0000000000000000"],
                              ["number", "401c000000000000"]]], "MAP callback must read D2")
    with session(exe) as ask:
        check(ask(book) == {"state": before["state"]}, "MAP load parity")
        digest = catalogue(ask)
        scalar = any(entry[1:] == [1, 2, 4] for kind in ("p", "k") for entry in digest[kind])
        table = any(s == 1 and top <= 2 <= bottom and 0 <= 4-left < len(heads)
                    and heads.count(heads[4-left]) == 1
                    for s, top, left, bottom, heads in digest["t"])
        check(scalar or table, f"MAP callback reads D2 but it has no read route: {digest}")


def statement(exe, oracle, rng, copies, text):
    row, col = rng.randint(1, 9), rng.randint(1, 7)
    heading = "=2026+1"
    labels = ["Receivables", "Inventory", "Equipment", "Deposits", "Cash", "Refunds",
              "Prepayments", "Advances", "Supplies", "Reserves", "Rent", "Insurance"]
    rng.shuffle(labels)
    fields = labels[:copies]
    value_col = letters(col+1)
    book = {"sheets": [[1, "Sheet1"]],
            "names": [["Opening", f"Sheet1!${value_col}${row+1}"]],
            "cells": [[1, row, col, "Account"], [1, row, col+1, heading],
                      [1, row+1, col, "Opening balance"], [1, row+1, col+1, "10.1"]]}
    formula = '=IF(Opening<20,"forecast",Opening)' if text else "=Opening*3"
    for r, field in enumerate(fields, row+2):
        book["cells"] += [[1, r, col, field], [1, r, col+1, formula]]
    direct = [1, row+1, col+1, "20.2"]
    before, after = snapshots(oracle, book, [[direct]])
    check(len(after["moved"]) == copies, "bad oracle control")
    with session(exe) as ask:
        check(ask(book) == {"state": before["state"]}, "statement load parity")
        digest = catalogue(ask)
        reply = ask({"patch": [["n", "Opening", 0, 0, direct[-1]]]})
        check(reply.get("state") == after["state"], "statement edit parity")
        actual = parse(reply["diff"])
        expected = compact_diff(2, after["moved"], digest)
        check(actual == expected, f"oracle moved {copies} output(s); subscribed KPI indices "
              f"{expected['k'][0]}, delivered {actual['k'][0]}; expected {expected}, got {actual}")
        for r, field in enumerate(fields, row+2):
            scalar = any(s == 1 and (rr, cc) == (r, col+1) and
                         label in (field, f"{field} / {heading}") for label, s, rr, cc in digest["k"])
            table = any(s == 1 and top == row and top < r <= bottom and
                        0 <= col+1-left < len(heads) and heads[col+1-left] == heading
                        for s, top, left, bottom, heads in digest["t"])
            check(scalar or table, f"lost {field!r} / {heading!r} at {value_col}{r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73)
    parser.add_argument("--already-built", action="store_true")
    args = parser.parse_args()
    binary = built_executable if args.already_built else build
    oracle, exe = binary("oracle"), binary("candidate")
    failures = 0
    cases = [("inventory", inventory, ()), ("text-sku", inventory, ("SKU", "BK-017")),
             ("repeated", repeated, (False,)),
             ("authored-suffix", repeated, (True,)), ("cash", statement, (1, False)),
             ("status", statement, (1, True)), ("ledger", statement, (9, False)),
             ("dispatch-status", dispatch_status, ()), ("offset-criterion", offset_criterion, ()),
             ("mapped-permit", mapped_permit, ())]
    for family, test, params in cases:
        try:
            test(exe, oracle, random.Random(f"{family}/{args.seed}"), *params)
            print(f"PASS {family}@{args.seed}")
        except AssertionError as err:
            failures += 1
            print(f"FAIL {family}@{args.seed}: {err}")
    print(f"Round-four inventory/statements: {failures}/{len(cases)} failed")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
