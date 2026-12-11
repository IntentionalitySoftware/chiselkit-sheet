"""Round-three statement/ledger addressability. Run with --seed 73 [--small].

Oracle snapshots and feasible six-array catalogues are frozen before candidate
startup. A table-only representation is legitimate, including for a KPI.
Large-budget describes after a refusal are diagnostic, never counted as passes.
"""

import argparse
from collections import Counter
import random

from fixtures import letters
from gate import build, built_executable, session
from red_detection import counter, declared_replay, reject_issued, snapshots, tiling
from red_detection_books import Book, freight_history
from referee import check, compact_diff, parse, wire


FAMILIES = ("cells119", "cells120", "cells121", "short121", "numbered_lines", "footer", "top_total")


class StatementBook(Book):
    def __init__(self, seed):
        self.rng = rng = random.Random(f"round3/statement/{seed}")
        self.r, self.c = rng.randint(3, 18), rng.randint(2, 12)
        self.data = rng.randint(11, 900)
        self.sheets = [[1, "Sheet1"], [self.data, "Operating plan"]]
        self.expect = {"s": self.sheets, "n": [], "p": [], "k": [], "t": [], "f": []}
        self.cells, self.groups = {}, {}


def make(family, seed, small):
    b = StatementBook(seed)
    s, h, c = b.data, b.r, b.c
    optional = {"p": [], "k": []}
    if family not in ("top_total", "footer"):
        if family == "numbered_lines":
            names = ["Scope 1 emissions", "Scope 2 emissions", "Scope 3 emissions"]
            heads, n = ["Opening", "Closing"], 6
        else:
            names = ["Cash", "Restricted cash", "Accounts receivable", "Inventory", "Equipment",
                     "Goodwill", "Land", "Buildings", "Bonds payable", "Retained earnings", "Equity"]
            if family == "short121":
                names = "Cash Rent Sales Tax Fees Fuel Oil Gas Land Debt Equity".split()
            heads = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov".split()
            n = int(family[5:])
        b.rng.shuffle(names)
        b.table(h, c, ["Account", *heads], len(names))
        for i, name in enumerate(names):
            row = h+i+1
            b.put(s, row, c, name)
            for j, head in enumerate(heads):
                if i*len(heads)+j >= n:
                    break
                col = c+j+1
                raw = b.rng.randrange(100, 1000) if j == 0 else f"={letters(col-1)}{row}+1"
                b.put(s, row, col, raw, "roll" if j else None)
                optional["k" if j else "p"].append([f"{name} / {head}", s, row, col])
        check(sum(map(len, optional.values())) == n, "authored statement size")
    else:
        header = h+1 if family == "top_total" else h
        row = header+1
        total = h if family == "top_total" else row+1
        b.table(header, c, ["Waybill", "Pallets", "Unit rate", "Billed charge"], 1)
        for j, raw in enumerate(["AWB-2734", "7", "54", f"={letters(c+1)}{row}*{letters(c+2)}{row}"]):
            b.put(s, row, c+j, raw)
        b.put(s, total, c, "Total freight")
        b.put(s, total, c+3, f"=SUM({letters(c+3)}{row}:{letters(c+3)}{row})")
        b.entry("k", "Total freight", s, total, c+3)
    if not small:
        freight_history(b)
        check(len(b.cells) >= 10_000, "not a 10k book")
    b.templates()
    return b, optional


def targets(b, optional):
    """Each field has authored acceptable scalar labels and/or table headers.

    Exercise the first and last record of every unrelated history column; all
    authored cells of the focus records, statement values and totals. Skip
    unauthored trailing periods.
    """
    fields = {}
    for kind in ("p", "k"):
        for label, *at in b.expect[kind]+optional[kind]:
            fields.setdefault(tuple(at), []).append((kind, label))
    for s, top, left, last, heads in b.expect["t"]:
        rows = range(top+1, last+1) if s == b.data else [top+1, last]
        for row in rows:
            for j, head in enumerate(heads):
                at = s, row, left+j
                if at not in b.cells:
                    continue
                routes = fields.setdefault(at, [])
                routes.append(("t", head))
                kind = "k" if b.cells[at].startswith("=") else "p"
                line = b.cells[s,row,left]
                for label in [f"{line} / {head}", *([head] if last == top+1 else [])]:
                    if (kind, label) not in routes:
                        routes.append((kind, label))
        # An immediately adjacent footer may be reported as the final report row.
        for label, sid, row, col in b.expect["k"]:
            if (sid, row) == (s, last+1) and left < col < left+len(heads):
                head = heads[col-left]
                fields[s, row, col].extend([("k", f"{label} / {head}"), ("t", head)])
    return fields


def resolve(digest, fields):
    sheets = dict(digest["s"])
    ids = Counter((kind, s, label) for kind in ("p", "k")
                  for label, s, _, _ in digest[kind])
    resolved, missing, mislabel = {}, [], []
    for at, routes in fields.items():
        s, row, col = at
        scalar, tables, wrong = [], [], []
        for kind in ("p", "k"):
            for label, sid, r, c in digest[kind]:
                if (sid, r, c) != at or ids[kind, sid, label] != 1:
                    continue
                if (kind, label) in routes:
                    scalar.append([kind, sheets[s], label])
                else:
                    wrong.append([kind, sheets[s], label])
        for idx, (sid, top, left, bottom, heads) in enumerate(digest["t"]):
            j = col-left
            if sid == s and top < row <= bottom and 0 <= j < len(heads) and heads.count(heads[j]) == 1:
                if ("t", heads[j]) in routes:
                    tables.append(["t", idx, heads[j], row-top-1])
                else:
                    wrong.append(["t", idx, heads[j], row-top-1])
        if scalar or tables:
            resolved[at] = (scalar or tables)[0]
        elif wrong:
            mislabel.append((at, routes, wrong))
            resolved[at] = wrong[0]
        else:
            missing.append((at, routes))
    return resolved, missing, mislabel


def prepare(b, optional, oracle, count):
    fields = targets(b, optional)
    ground = [[*at, str(30001+i)] for i, at in enumerate(fields)]
    # In the one-record register, isolate its ID. Even when the field is
    # absent, the other issued routes can still be tested against the oracle.
    keys = {tuple(row[:3]) for row in ground if row[0] == b.data and row[2] == b.c}
    batches = ([[row for row in ground if tuple(row[:3]) not in keys],
                [row for row in ground if tuple(row[:3]) in keys]]
               if len(keys) == 1 else [ground])
    snaps = snapshots(oracle, b.book(), batches)
    fixed, _ = declared_replay(b, fields)
    check(snapshots(oracle, fixed, batches) == snaps, "declarations changed upstream replay")
    states = [snap["state"] for snap in snaps]
    check(len(set(states)) == len(states), "coverage writes left state unchanged")
    tiling(b, b.expect["f"])
    compact = b.expect
    full = {**compact, **{k: compact[k]+v for k, v in optional.items()}}
    keys, missing, wrong = resolve(compact, fields)
    check(len(keys) == len(fields) and not missing and not wrong, "incomplete compact reference")
    ref_n, full_n = count(wire(compact)), count(wire(full))
    check(ref_n <= 1500, f"reference infeasible: {ref_n}")
    return fields, batches, snaps, ref_n, full_n


def compare(b, optional, prepared, exe, count):
    fields, batches, snaps, ref_n, _ = prepared
    errors = []
    with session(exe) as ask:
        state = snaps[0]["state"]
        check(ask(b.book()) == {"state": state}, "load differs from upstream")
        answer = ask({"describe": 1500})
        if "digest" not in answer:
            errors.append(f"describe(1500) refused; complete reference={ref_n}")
            answer = ask({"describe": 500000})
        check("digest" in answer, "no diagnostic digest")
        text = answer["digest"]
        n = count(text)
        if not errors and n > 1500:
            errors.append(f"issued {n} tokens for budget 1500")
        digest = parse(text)
        check(set(digest) == set(b.expect), "digest schema")
        for k in ("s", "n"):
            check(sorted(digest[k]) == sorted(b.expect[k]), f"wrong {k}")
        tiling(b, digest["f"])
        keys, missing, wrong = resolve(digest, fields)
        if missing:
            errors.append(f"{len(missing)} unreachable; first={missing[0]}")
        if wrong:
            errors.append(f"{len(wrong)} only mislabelled; first={wrong[0]}")
        try:
            reject_issued(ask, digest, state, [])
            noop = ask({"patch": []})
            check(noop.get("state") == state and parse(noop["diff"]) == compact_diff(2, [], digest),
                  "rejection consumed a transaction")
        except AssertionError as err:
            errors.append(str(err))
        sugar = sum(item in digest[k] for k in optional for item in optional[k])
    fixed, members = declared_replay(b, fields)
    with session(exe) as ask:
        check(ask(fixed) == {"state": state}, "declared replay load differs")
        answer = ask({"describe": 1500})
        if "digest" not in answer:
            errors.append("declared replay refused 1500 tokens")
            answer = ask({"describe": 500000})
        elif count(answer["digest"]) > 1500:
            errors.append("declared replay issued more than 1500 tokens")
        check("digest" in answer, "no declared replay diagnostic digest")
        digest = parse(answer["digest"])
        check(sorted(digest["n"]) == sorted(fixed["names"]), "declared replay names")
        fixed_keys, missing, wrong = resolve(digest, fields)
        if missing or wrong:
            errors.append(f"declared replay: {len(missing)} unreachable, {len(wrong)} mislabelled")
        grounded = 0
        for tx, (batch, snap) in enumerate(zip(batches, snaps[1:], strict=True), 2):
            ops = []
            for s, r, c, raw in batch:
                at = (s, r, c)
                key = fixed_keys.get(at)
                ops.append([*(key if key and key[0] == "p" else members[at]), raw])
            reply = ask({"patch": ops})
            check(reply.get("state") == snap["state"] and
                  parse(reply["diff"]) == compact_diff(tx, snap["moved"], digest),
                  "declared/scalar routes failed the independent direct-write oracle")
            grounded += len(batch)
        print(f"  wire={n} tokens; {grounded}/{len(fields)} oracle-verified replay writes; "
              f"{sugar}/{sum(map(len, optional.values()))} statement labels (advisory)")
    return errors


def run(args):
    executable = built_executable if args.already_built else build
    oracle = executable("oracle")
    pending = []
    failures = 0
    with session(counter()) as count:
        check(count("hello world") == 2, "independent token counter")
        for family in args.family or FAMILIES:
            b, optional = make(family, args.seed, args.small)
            prepared = prepare(b, optional, oracle, count)
            if family == "short121":
                check(prepared[-1] <= 1500, "short-label reference must fit with all 121 scalar labels")
            print(f"{family}: upstream OK; {len(b.cells)} cells; reference tokens: "
                  f"table-addressable={prepared[-2]}, with statement labels={prepared[-1]}", flush=True)
            pending.append((family, b, optional, prepared))
        if not args.oracle_only:
            exe = executable("candidate")
            for family, b, optional, prepared in pending:
                try:
                    errors = compare(b, optional, prepared, exe, count)
                except AssertionError as exc:
                    errors = [str(exc)]
                failures += bool(errors)
                print(f"{family}: {'; '.join(errors) if errors else 'PASS'}", flush=True)
    print(f"Round-three statements: {failures} hard failures")
    return int(failures != 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73)
    parser.add_argument("--family", choices=FAMILIES, action="append")
    parser.add_argument("--small", action="store_true", help="omit the unrelated historical ledger")
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--already-built", action="store_true")
    raise SystemExit(run(parser.parse_args()))
