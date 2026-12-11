"""Seeded, oracle-first M3 red team. Run with python3 -B scripts/m3-integrity-campaign.py."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random
import struct
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests/m3"))
from gate import FIXTURES, build, check, run, wire
from integrity import (CYCLE, LAST_ROW, ORPHAN, OVERRIDE, _entries, _flag, _ordered,
                       _step, assert_silent_tamper, expected_flags)


def copy_scope():
    # Unary plus on the sum is not unary plus on its left operand.
    cells = [(1, 1, 1, "=+(1+2)"), (1, 2, 1, "3"), (1, 3, 1, "=+1+2")]
    s = {"sheets": [[1, "Sheet1"]], "names": [],
         "steps": [_step(cells), _step([(1, 3, 1, "=+((1)+2)")]), _step(cells)]}
    return s, [[], [_flag(OVERRIDE, (1, 2, 1))], []]


def range_template():
    cells = [(1, r, c, "1") for r in (1, 3) for c in (1, 2)]
    cells.extend([(1, 1, 3, "=SUM(A1:B1)"), (1, 3, 3, "=SUM(A3 : B3)")])
    center = (1, 2, 3)
    s = {"sheets": [[1, "Sheet1"]], "names": [], "steps": [
        _step(cells), _step([(*center, "2")]), _step([(1, 3, 3, "=SUM((A3):B3)")]),
        _step([(1, 3, 3, "=SUM(A3:B3)")]), _step([(*center, "")])]}
    fault = [_flag(OVERRIDE, center)]
    return s, [[], fault, fault, fault, []]


def campaign(f, clean, oracle, rng):
    tab, other = rng.sample(range(100, 1 << 30), 2)
    sheets = [*f["sheets"], [tab, "Audit"], [other, "Bridge"]]
    s = {"sheets": sheets, "names": f["names"], "steps": [_step(f["cells"])]}
    entries = _entries(clean)
    base, tamper, merge, split, repair = [], [], [], [], []
    silent, overrides, orphans, separate, merged, retained = [], [], [], [], [], []
    more_base, more_tamper, more_merge, more_split, more_repair = [], [], [], [], []
    more_orphans, more_retained, more_cycles = [], [], []

    def choose_numeric(sheet):
        return sorted(a for a, (_, val, stored) in entries.items()
                      if a[0] == sheet and stored and val[0] == "number")

    # Both run edges, adjacent overrides, and seeded samples from native model formulas.
    forced = {(3, r, 6) for r in (4, 5, 1002, 1003)} | {(4, 4, c) for c in (2, 3, 12, 13)}
    for sheet, count in [(3, 96), (4, 32)]:
        eligible = set(choose_numeric(sheet))
        edges = {a for a in forced if a[0] == sheet}
        check(edges <= eligible, f"non-numeric model run edge on sheet {sheet}")
        for a in sorted(edges | set(rng.sample(sorted(eligible - edges), count - len(edges)))):
            raw, (_, bits), _ = entries[a]
            value, = struct.unpack(">d", bytes.fromhex(bits))
            tamper.append((*a, repr(value)))
            repair.append((*a, raw))
            silent.append(_flag(OVERRIDE, a))

    native_orphan = (3, 1004, 2)
    tamper.append((*native_orphan, "42"))
    repair.append((*native_orphan, ""))
    orphans.append(_flag(ORPHAN, native_orphan))

    # At row 1 and row 1048576 one of the candidate rows is out of bounds.
    for edge, adjacent in [(1, 2), (LAST_ROW, LAST_ROW - 1)]:
        base.append((other, edge, 1, f"=SUM(Audit!XFD{edge})"))
        tamper.append((tab, adjacent, 16384, "5"))
        repair.append((tab, adjacent, 16384, ""))
        orphans.append(_flag(ORPHAN, (tab, adjacent, 16384)))

    edge_orphans = orphans.copy()
    rows = rng.sample(range(2000, 12000, 10), 40)
    for i, r in enumerate(rows):
        # A singleton signed formula, a new structural hole, and an adjacent legal
        # input between incompatible formulas. A hole has no committed preimage.
        solo, hole = (tab, r, 8), (tab, r, 12)
        left, right = (tab, r, 11), (tab, r, 13)
        templates = [(f"=K$1+$A{r}", f"=((M$1)) + $A{r}"),
                     ("=SUM(K$1:K$2)", "=SUM(M$1 : M$2)"),
                     ("=SUM(K$1:K$2)", "=SUM((M$1):M$2)")]
        lhs, rhs = templates[i % len(templates)]
        base.extend([(*solo, f"-A{r}"), (*left, lhs), (*right, rhs),
                     (other, r, 11, f"=K$1+$A{r}"), (other, r, 12, "'keep"),
                     (other, r, 13, f"=$A{r}+M$1")])
        tamper.extend([(*solo, "'frozen"), (*hole, "TRUE")])
        overrides.extend([_flag(OVERRIDE, solo), _flag(OVERRIDE, hole)])
        # Coalesced clear does not end a witness if both committed states are literals.
        merge.extend([(*solo, ""), (*solo, "5")])
        repair.extend([(*solo, f"-A{r}"), (*hole, "")])

        # Vary heights, widths and expression shape. Duplicate witnesses must
        # collapse; a single inbound read suppresses its entire adjacent group.
        h, w = rng.randint(1, 3), rng.randint(2, 5)
        last = chr(64 + w)
        rect = f"Audit!A{r}:{last}{r+h-1}"
        expr = (rect, f"OFFSET(Audit!A{r},0,0,{h},{w})", f'INDIRECT("{rect}")')[i % 3]
        base.append((other, r, 7, f"=SUM({expr},{expr})"))
        groups = []
        for adj in (r - 1, r + h):
            cs = sorted(rng.sample(range(1, w + 1), 2))
            group = [(tab, adj, c) for c in cs]
            groups.append(group)
            for a in group:
                tamper.append((*a, str(rng.randint(-200, 200))))
                repair.append((*a, ""))
            base.append((tab, adj, w + 1, "77"))
            if i % 3 == 0:
                orphans.append(_flag(ORPHAN, *group))
        _, adj, col = groups[0][0]
        merge.append((other, r, 6, f"=Audit!{chr(64+col)}{adj}"))
        split.append((other, r, 6, ""))
        if i % 3 == 0:
            retained.append(_flag(ORPHAN, *groups[1]))
        else:
            # Keep the dynamic rectangle and adjacent numbers untouched as negatives.
            # Seed a second, explicitly named rectangle in AA:AE for positive coverage.
            explicit = f"Audit!AA{r}:A{last}{r+h-1}"
            more_base.append((other, r, 27, f"=SUM({explicit},{explicit})"))
            for n, group in enumerate(groups):
                shifted = [(sid, row, c + 26) for sid, row, c in group]
                for a in shifted:
                    more_tamper.append((*a, "42"))
                    more_repair.append((*a, ""))
                more_orphans.append(_flag(ORPHAN, *shifted))
                if n == 1:
                    more_retained.append(_flag(ORPHAN, *shifted))
            more_merge.append((other, r, 28, f"=Audit!A{chr(64+col)}{adj}"))
            more_split.append((other, r, 28, ""))

        # Two cross-sheet SCCs joined in only one direction until a return
        # edge is added. A downstream caller is never a component member.
        p, q, u, v = (tab, r, 16), (other, r, 17), (tab, r, 18), (other, r, 19)
        self_ref = (other, r, 22)
        base.extend([(*p, "=1"), (*q, f"=Audit!P{r}+Audit!R{r}"),
                     (*u, "=2"), (*v, f"=Audit!R{r}"),
                     (tab, r, 20, f"=Bridge!S{r}"), (*self_ref, "=0")])
        tamper.extend([(*p, f"=Bridge!Q{r}"), (*u, f"=Bridge!S{r}"),
                       (*self_ref, f'=INDIRECT("V{r}")')])
        merge.append((*v, f"=Audit!R{r}+Audit!P{r}"))
        split.append((*v, f"=Audit!R{r}"))
        repair.extend([(*p, "=1"), (*u, "=2"), (*self_ref, "=0")])
        separate.extend([_flag(CYCLE, p, q), _flag(CYCLE, u, v)])
        merged.append(_flag(CYCLE, p, q, u, v))
        explicit_self = (other, r, 23)
        more_base.append((*explicit_self, "=0"))
        more_tamper.append((*explicit_self, f"=IF(FALSE,W{r},1)"))
        more_repair.append((*explicit_self, "=0"))
        more_cycles.append(_flag(CYCLE, explicit_self))

    rng.shuffle(tamper)
    r = rng.choice(rows)
    variant = [(tab, r, 24, "=+(X$1+2)"), (tab, r, 25, "2"), (tab, r, 26, "=+Z$1+2")]
    s["steps"].extend(map(_step, [base, tamper, merge, split, repair, variant]))
    all_overrides = silent + overrides
    ordinary = _ordered(all_overrides + orphans + separate)
    wanted = [[], [], ordinary, _ordered(all_overrides + edge_orphans + retained + merged),
              ordinary, [], []]
    extra_edits = ([], more_base, more_tamper, more_merge, more_split, more_repair, [])
    static = {**s, "steps": [_step(step["cells"] + edits)
                             for step, edits in zip(s["steps"], extra_edits, strict=True)]}
    more_faults = more_orphans + more_cycles
    extra_labels = ([], [], more_faults, more_retained + more_cycles, more_faults, [], [])
    fortified = [_ordered(old + new) for old, new in zip(wanted, extra_labels, strict=True)]
    for label, book, reports in [("original-seed", s, wanted), ("static-seed", static, fortified)]:
        snaps = run(oracle, book)
        assert_silent_tamper(snaps[1], snaps[2], silent)
        actual = expected_flags(book, snaps)
        for tx, (got, want) in enumerate(zip(actual, reports, strict=True), 1):
            check(got == want, f"{label} tx {tx}: oracle/referee disagrees with planted labels; "
                  f"missing={[flag for flag in want if flag not in got][:2]}, "
                  f"extra={[flag for flag in got if flag not in want][:2]}")
        if label == "static-seed":
            counts = Counter(f["kind"] for f in actual[2])
            check(counts == {OVERRIDE: 208, ORPHAN: 83, CYCLE: 120},
                  f"positive static fault mix differs from the 411/book lock: {counts}")
        yield label, book, actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=73173)
    parser.add_argument("--fixture", choices=[p.stem for p in FIXTURES.glob("*.json")])
    parser.add_argument("--micro-only", action="store_true")
    parser.add_argument("--oracle-only", action="store_true",
                        help="audit all planted labels without building or running the candidate")
    parser.add_argument("--profile", choices=["debug", "release"], default="release")
    args = parser.parse_args()
    print(f"Integrity campaign: seed={args.seed} profile={args.profile}", flush=True)
    oracle = build(args.profile, "oracle")
    micros = {"copy-unary-scope": copy_scope, "copy-range-template": range_template}
    jobs = []
    for name, make in micros.items():
        s, labels = make()
        snaps = run(oracle, s)
        if name == "copy-range-template":
            for snap in snaps:
                entries = _entries(snap)
                for r in (1, 3):
                    check(entries[1, r, 3][1:] == [["number", "4000000000000000"], True],
                          "upstream did not evaluate the equivalent range formulas to two")
        check(expected_flags(s, snaps) == labels, f"oracle/referee disagrees on {name}")
        jobs.append((name, s, labels))
    if not args.micro_only:
        for path in sorted(FIXTURES.glob("*.json")):
            if args.fixture and args.fixture != path.stem:
                continue
            rng = random.Random(f"{args.seed}/{path.stem}")
            f = json.loads(path.read_bytes())
            original = {"sheets": f["sheets"], "names": f["names"], "steps": [_step(f["cells"])]}
            clean, = run(oracle, original)
            check(expected_flags(original, [clean]) == [[]], f"{path.stem}: unclean fixture")
            jobs.append((path.stem + "/original", original, [[]]))
            for label, s, labels in campaign(f, clean, oracle, rng):
                jobs.append((path.stem + "/" + label, s, labels))
                counts = dict(Counter(f["kind"] for f in labels[2]))
                print(f"  oracle {path.stem}/{label}: silent=128 faults={counts} "
                      f"transactions={[len(report) for report in labels]}", flush=True)

    if args.oracle_only:
        print("All oracle/referee reports match their planted labels.")
        return
    candidate = build(args.profile, "candidate")
    failed = []

    def compare(name, actual, labels):
        for tx, (row, want) in enumerate(zip(actual, labels, strict=True), 1):
            if row["flags"] == wire(want):
                continue
            got = json.loads(row["flags"])
            missing = [f for f in want if f not in got]
            extras = [f for f in got if f not in want]
            failed.append(f"{name} tx={tx} missing={len(missing)} {missing[:1]} "
                          f"extra={len(extras)} {extras[:1]} (expected {len(want)}, got {len(got)})")

    with TemporaryDirectory() as tmp:
        for name, s, labels in jobs:
            if name in micros:
                journal = Path(tmp, name + ".sqlite")
                compare(name, run(candidate, s, "record", journal), labels)
                replay = {**s, "steps": [_step([]) for _ in s["steps"]]}
                compare(name + "/replay", run(candidate, replay, "replay", journal), labels)
            else:
                compare(name, run(candidate, s, "fixture"), labels)
                print(f"  candidate {name} checked {len(labels)} transactions", flush=True)
    check(not failed, "\n" + "\n".join(failed))
    print("All integrity reports exact.")


if __name__ == "__main__":
    main()
