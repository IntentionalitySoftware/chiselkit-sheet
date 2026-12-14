"""M11 changes step (docs/contracts/m11.md §4): in seeded sessions of realistic edits (structural
ones included), every write's change set is exact against full reads before and after it, a viewer
that only replays change sets stays equal to the grid, changesSince returns the same change sets
after restarts and past snapshots, truncation, and ChangesUnavailable."""

import json
import sys
import tempfile
from pathlib import Path

from harness import (ROOT, SEED, Failures, Workerd, b, build, check_change, ctx, details, new_workbook, read_grid, replay,
                     session, short, stage)
from mirror import Generator, Mirror, entry
from structure import Book

XLSX = ROOT / "tests/m8/fixtures/revenue-v1.xlsx"
SESSIONS = [(SEED + 100, 30), (SEED + 101, 30), (SEED + 102, 70)]


def run_session(bridge, failures, seed, batches):
    """Returns (book, [change sets]) or None after a failure."""
    mirror = Mirror()
    try:
        generator = Generator(seed, mirror)
        book = Book(bridge)
        before = read_grid(bridge, ctx(book.id))
        viewer = before
        recorded = []
        for step in range(batches):
            edits = [entry(op) for op in generator.batch()]
            result = book.apply(edits)
            if not result.ok:
                failures.append(f"seed {seed} batch {step}: {result.describe()}")
                return None
            value = result.value
            failures.check(f"seed {seed} batch {step}: apply value keys", sorted(value) == ["changes", "diff", "previous", "tx"],
                           sorted(value))
            after = read_grid(bridge, ctx(book.id))
            if isinstance(after, str) or isinstance(before, str):
                failures.append(f"seed {seed} batch {step}: {after if isinstance(after, str) else before}")
                return None
            changes = value.get("changes")
            problems = check_change(before, changes, after, value["tx"])
            if problems:
                failures.append(f"seed {seed} batch {step} {short(edits, 400)}: " + "; ".join(problems[:6]))
                return None
            viewer = replay(viewer, changes)
            if viewer != after:
                failures.append(f"seed {seed} batch {step}: a viewer replaying change sets differs: {viewer.diff(after)}")
                return None
            recorded.append(changes)
            before = after
        return book, recorded
    finally:
        mirror.close()


def since(bridge, book, tx):
    return bridge.call("changesSince", ctx(book.id), {"tx": tx})


def imports(failures, bridge):
    """create and open land as tx 0 without change data; the next write lists only its own cells (§4)."""
    csv = "".join(",".join(str(r * 10 + c) for c in range(10)) + "\n" for r in range(2000)).encode()
    for label, method, payload in (("create", "create", {}),
                                   ("open csv (20,000 cells)", "open", {"format": "csv", "bytes": b(csv)}),
                                   ("open xlsx", "open", {"format": "xlsx", "bytes": b(XLSX.read_bytes())})):
        book = new_workbook()
        made = bridge.call(method, ctx(book), payload)
        if not failures.check(label, made.ok, made.describe()):
            continue
        failures.expect(f"{label}: one transaction, tx 0", made.value.get("tx"), "0")
        failures.check(f"{label}: no change data in its value", not {"changes", "previous"} & set(made.value), sorted(made.value))
        failures.expect(f"{label}: head", (bridge.call("head", ctx(book), {}).value or {}).get("tx"), "0")
        empty = bridge.call("changesSince", ctx(book), {"tx": "0"})
        failures.expect(f"{label}: changesSince 0 right after", empty.value if empty.ok else empty.describe(),
                        {"tx": "0", "changes": []})
        wrote = bridge.call("apply", ctx(book), {"requestId": 1, "edits": [{"ref": "Z5000", "input": "1"}]})
        changes = (wrote.value or {}).get("changes") or {}
        cells = changes.get("cells")
        failures.expect(f"{label}: the next write lists only its own cell",
                        [(c.get("row"), c.get("col")) for c in cells] if isinstance(cells, list) else wrote.describe(),
                        [(5000, 26)])
        later = bridge.call("changesSince", ctx(book), {"tx": "0"})
        failures.expect(f"{label}: changesSince 0 after it", later.value if later.ok else later.describe(),
                        {"tx": "1", "changes": [changes]})


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "run"
        state = Path(tmp) / "state"
        bridge, server = session(directory, state=state)
        books = []
        try:
            with failures.guard("imports"):
                imports(failures, bridge)
            for seed, batches in SESSIONS:
                done = run_session(bridge, failures, seed, batches)
                if done:
                    books.append(done)
            for book, recorded in books:
                head = str(len(recorded))
                for start in (0, 1, len(recorded) // 2, len(recorded) - 1, len(recorded)):
                    got = since(bridge, book, str(start))
                    failures.expect(f"changesSince {start} of {head}",
                                    json.dumps(got.value, sort_keys=True) if got.ok else got.describe(),
                                    json.dumps({"tx": head, "changes": recorded[start:]}, sort_keys=True))
                failures.expect("changesSince past the head", since(bridge, book, str(len(recorded) + 1)).code, "InvalidRequest")

            # Truncation: more than 10,000 changed cells.
            big = Book(bridge)
            before = read_grid(bridge, ctx(big.id))
            wide = big.apply([{"op": "setFormat", "ref": "A1:J1000", "format": "0.00"}, {"ref": "K1", "input": "1"}])
            if failures.check("a write changing 10,001 cells", wide.ok, wide.describe()):
                changes = wide.value["changes"]
                failures.expect("it is truncated", (changes.get("truncated"), changes.get("cells")), (True, None))
                failures.expect("and still exact in structure", changes.get("structure"), [])
                failures.expect("changesSince over it", since(bridge, big, "0").code, "ChangesUnavailable")
                info = details(since(bridge, big, "0")) or {}
                failures.expect("ChangesUnavailable details", (info.get("headTx"), info.get("reason")), ("1", "size"))
            exact = big.apply([{"op": "setFormat", "ref": "L1:U1000", "format": "0.00"}])
            failures.expect("10,000 changed cells are not truncated",
                            (exact.value or {}).get("changes", {}).get("truncated"), None)
            failures.expect("10,000 cells listed", len((exact.value or {}).get("changes", {}).get("cells") or []), 10000)

            # The gap: more than 1,000 transactions missing.
            gap = Book(bridge)
            for _ in range(1001):
                gap.apply([])
            failures.expect("1,001 missing transactions", since(bridge, gap, "0").code, "ChangesUnavailable")
            info = details(since(bridge, gap, "0")) or {}
            failures.expect("gap details", (info.get("headTx"), info.get("reason")), ("1001", "gap"))
            full = since(bridge, gap, "1")
            failures.check("1,000 missing transactions are served", full.ok and len(full.value["changes"]) == 1000,
                           full.describe())
            bridge.observer.merge_into(failures)
        finally:
            server.stop()

        # Cold open (a fresh process over the same storage): the same change sets.
        server = Workerd(directory, state)
        bridge = server.start()
        try:
            for book, recorded in books:
                book.bridge = bridge
                got = since(bridge, book, "0")
                failures.expect("changesSince after a restart", json.dumps(got.value, sort_keys=True) if got.ok else got.describe(),
                                json.dumps({"tx": str(len(recorded)), "changes": recorded}, sort_keys=True))
        finally:
            server.stop()
    return failures.report("changes")


if __name__ == "__main__":
    sys.exit(main())
