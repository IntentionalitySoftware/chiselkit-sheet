"""M11 structure step (docs/contracts/m11.md §2): Excel's golden cases, every refusal, atomic and
ordered batches, tab IDs, and the seeded differential against pristine IronCalc with the register
cut (cells, formulas, values, formats, displays, spills, tabs and names) after every write."""

import sys
import tempfile
from pathlib import Path

from golden import REFUSALS, STRUCTURE
from golden_run import problems as golden_problems, split
from harness import SEED, Failures, build, cell_ref, ctx, details, new_workbook, read_grid, session, short
from mirror import Generator, Mirror, compare, entry

SESSIONS, BATCHES = 4, 25


class Book:
    """One hosted workbook and its next request id."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.id = new_workbook()
        self.key = 0
        created = bridge.call("create", ctx(self.id), {})
        if not created.ok:
            raise RuntimeError(f"create: {created.describe()}")

    def apply(self, edits, **extra):
        self.key += 1
        return self.bridge.call("apply", ctx(self.id), {"requestId": self.key, "edits": edits, **extra})

    def call(self, method, payload):
        return self.bridge.call(method, ctx(self.id), payload)


def golden(bridge, failures):
    for case in STRUCTURE:
        book = Book(bridge)
        setup = book.apply([entry(op) for op in case["setup"]])
        if not setup.ok:
            failures.append(f"golden {case['id']}: setup {setup.describe()}")
            continue
        done = book.apply([entry(op) for op in case["ops"]])
        if not done.ok:
            failures.append(f"golden {case['id']}: {done.describe()}")
            continue

        def cell(tab, row, col):
            read = book.call("read", {"ref": cell_ref(tab, row, col), "formulas": True})
            return (read.value["formulas"][0][0], read.value["values"][0][0]) if read.ok else read.describe()

        def names():
            inspected = book.call("inspect", {})
            return {n["name"]: n["definition"] for n in inspected.value["names"]} if inspected.ok else inspected.describe()

        def tabs():
            inspected = book.call("inspect", {})
            return [name for _, name in inspected.value["sheets"]] if inspected.ok else inspected.describe()

        for problem in golden_problems(case, cell, names, tabs):
            failures.append(f"golden {case['id']} (Excel): {problem}")


def refusals(bridge, failures):
    for label, setup, bad, code, reason in REFUSALS:
        book = Book(bridge)
        if setup and not book.apply([entry(op) for op in setup]).ok:
            failures.append(f"refusal {label}: setup failed")
            continue
        before = read_grid(bridge, ctx(book.id))
        head = (book.call("head", {}).value or {}).get("tx")
        refused = book.apply([bad])
        failures.expect(f"refusal {label}: code", refused.code, code)
        if reason is not None and refused.code == code:
            failures.expect(f"refusal {label}: details.reason", (details(refused) or {}).get("reason"), reason)
        failures.expect(f"refusal {label}: no tx", (book.call("head", {}).value or {}).get("tx"), head)
        after = read_grid(bridge, ctx(book.id))
        failures.check(f"refusal {label}: nothing changed", isinstance(before, str) or before == after,
                       after if isinstance(after, str) else after.diff(before))
        again = book.bridge.call("apply", ctx(book.id), {"requestId": book.key, "edits": [{"ref": "Z1", "input": "1"}]})
        failures.check(f"refusal {label}: its key stays unused", again.ok, again.describe())

    # A valid structural entry followed by a refused one: the whole batch is refused.
    book = Book(bridge)
    book.apply([{"ref": "A1", "input": "1"}, {"ref": "B1", "input": "=A1"}])
    before = read_grid(bridge, ctx(book.id))
    refused = book.apply([{"op": "insertRows", "ref": "1:1"}, {"op": "addSheet", "name": "Sheet1"}])
    failures.expect("atomic batch: refused", refused.code, "InvalidStructure")
    failures.check("atomic batch: the insert did not happen", read_grid(bridge, ctx(book.id)) == before)

    # Tab IDs: one more than the largest ever used, and an explicit unused ID.
    book = Book(bridge)
    book.apply([{"op": "addSheet", "name": "Two"}, {"op": "addSheet", "name": "Three"}])
    book.apply([{"op": "deleteSheet", "sheet": "Three"}, {"op": "addSheet", "name": "Four"},
                {"op": "addSheet", "name": "Seven", "id": 7, "index": 0}])
    inspected = book.call("inspect", {})
    failures.expect("tab IDs and positions", inspected.value and inspected.value["sheets"],
                    [[7, "Seven"], [1, "Sheet1"], [2, "Two"], [4, "Four"]])


def differential(bridge, failures, seed):
    mirror = Mirror()
    try:
        generator = Generator(seed, mirror)
        book = Book(bridge)
        for step in range(BATCHES):
            ops = generator.batch()
            edits = [entry(op) for op in ops]
            result = book.apply(edits)
            if not result.ok:
                failures.append(f"seed {seed} batch {step}: {short(edits, 500)} -> {result.describe()}")
                return
            got = read_grid(bridge, ctx(book.id))
            if isinstance(got, str):
                failures.append(f"seed {seed} batch {step}: {got}")
                return
            found = compare(got, mirror.expected(), mirror.deleted)
            if found:
                failures.append(f"seed {seed} batch {step} after {short(edits, 600)}: " + "; ".join(found[:6]))
                return
    finally:
        mirror.close()


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        bridge, server = session(Path(tmp))
        try:
            golden(bridge, failures)
            refusals(bridge, failures)
            for i in range(SESSIONS):
                differential(bridge, failures, SEED + i)
            bridge.observer.merge_into(failures)
        finally:
            server.stop()
    return failures.report("structure")


if __name__ == "__main__":
    sys.exit(main())
