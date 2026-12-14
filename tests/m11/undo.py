"""M11 undo step (docs/contracts/m11.md §5): previous round trips for every entry kind and over
seeded sessions, baseTx conflicts and non-conflicts, revertTo round trips and their undo, read /
inspect / export at past transactions, and head."""

import random
import re
import sys
import tempfile
from pathlib import Path

from harness import (SEED, Failures, Workerd, b, build, ctx, databases, details, new_workbook, read_grid, readonly, session,
                     short, tables, unbytes)
from mirror import Generator, Mirror, entry
from structure import Book

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m10"))
from reference import Reference  # noqa: E402  (the M8 library, tests/m10/reference.py)

BASE = [{"ref": "A1", "input": "10"}, {"ref": "A2", "input": "=A1*2"}, {"ref": "B1", "input": "text"},
        {"ref": "C3", "input": "=SUM(A1:A5)"}, {"op": "setFormat", "ref": "A1:A2", "format": "0.00"},
        {"op": "addSheet", "name": "Data"}, {"ref": "Data!A5", "input": "3"}, {"ref": "Data!B1", "input": "=Sheet1!A1+A5"},
        {"ref": "D1", "input": "=Data!A5*2"}, {"op": "defineName", "name": "Rate", "scope": None, "definition": "=Data!$A$5"},
        {"op": "defineName", "name": "Loc", "scope": "Data", "definition": "=Data!$B$1"}, {"ref": "E1", "input": "=Rate+1"}]
KINDS = [
    ("overwrite, clear and a duplicate write", [{"ref": "A1", "input": "7"}, {"ref": "B1", "input": ""},
                                                {"ref": "F9", "input": "x"}, {"ref": "F9", "input": "y"}]),
    ("setFormat", [{"op": "setFormat", "ref": "A1:C3", "format": "#,##0.0"}]),
    ("insertRows", [{"op": "insertRows", "ref": "2:3"}]),
    ("deleteRows", [{"op": "deleteRows", "ref": "1:1"}]),
    ("deleteRows on another tab", [{"op": "deleteRows", "ref": "Data!5:5"}]),
    ("insertColumns", [{"op": "insertColumns", "ref": "A:B"}]),
    ("deleteColumns", [{"op": "deleteColumns", "ref": "A:A"}]),
    ("addSheet", [{"op": "addSheet", "name": "New", "index": 0}]),
    ("renameSheet", [{"op": "renameSheet", "sheet": "Data", "name": "My Data"}]),
    ("deleteSheet", [{"op": "deleteSheet", "sheet": "Data"}]),
    ("moveSheet", [{"op": "moveSheet", "sheet": "Data", "index": 0}]),
    ("defineName (new and replaced)", [{"op": "defineName", "name": "Rate", "scope": None, "definition": "=Sheet1!$A$1"},
                                       {"op": "defineName", "name": "Other", "scope": None, "definition": "=Sheet1!$B$1"}]),
    ("deleteName", [{"op": "deleteName", "name": "Loc", "scope": "Data"}]),
    ("a mixed batch", [{"op": "insertRows", "ref": "1:1"}, {"ref": "A1", "input": "head"},
                       {"op": "renameSheet", "sheet": "Data", "name": "D2"}, {"ref": "'D2'!C1", "input": "=A5"},
                       {"op": "setFormat", "ref": "A2", "format": "0%"}]),
]
CANONICAL = re.compile(r"'(?:[^']|'')+'!\$[A-Z]{1,3}\$[0-9]+")


def undo_round_trip(failures, bridge, label, setup, edits):
    book = Book(bridge)
    if setup and not book.apply(setup).ok:
        failures.append(f"{label}: setup failed")
        return
    before = read_grid(bridge, ctx(book.id))
    done = book.apply(edits)
    if not failures.check(f"{label}: applies", done.ok, done.describe()):
        return
    previous = done.value.get("previous")
    if not failures.check(f"{label}: previous is an edit list", isinstance(previous, list), short(previous)):
        return
    for e in previous:
        if "input" in e and not CANONICAL.fullmatch(e.get("ref", "")):
            failures.append(f"{label}: previous cell entry {e} is not a canonical reference")
            break
    undone = book.apply(previous, baseTx=done.value["tx"])
    if not failures.check(f"{label}: undo applies with baseTx", undone.ok, undone.describe()):
        return
    after = read_grid(bridge, ctx(book.id))
    failures.check(f"{label}: undo restores the grid, tabs and names", after == before,
                   after if isinstance(after, str) else after.diff(before))
    redo = book.apply(undone.value.get("previous") or [], baseTx=undone.value["tx"])
    failures.check(f"{label}: undoing the undo redoes it", redo.ok and read_grid(bridge, ctx(book.id)) ==
                   read_grid(bridge, ctx(book.id), at=done.value["tx"]), redo.describe())


def conflicts(failures, bridge):
    book = Book(bridge)
    t1 = book.apply([{"ref": "A1", "input": "1"}, {"ref": "A2", "input": "=A1*2"}]).value["tx"]
    t2 = book.apply([{"ref": "B1", "input": "2"}]).value["tx"]
    head = lambda: book.call("head", {}).value["tx"]
    ok = book.apply([{"ref": "A1", "input": "3"}], baseTx=t1)
    failures.check("no conflict: the target was written at or before baseTx", ok.ok, ok.describe())
    ok = book.apply([{"ref": "A2", "input": "=A1*3"}], baseTx=t1)
    failures.check("no conflict: a recalculated value is not a write", ok.ok, ok.describe())
    current = head()
    refused = book.apply([{"ref": "C1", "input": "x"}, {"ref": "B1", "input": "9"}], baseTx=t1)
    failures.expect("conflict on a cell written after baseTx", refused.code, "Conflict")
    if refused.code == "Conflict":
        failures.expect("conflict details", details(refused),
                        {"headTx": current, "cells": ["'Sheet1'!$B$1"], "structural": False})
    failures.expect("a conflict commits nothing", head(), current)
    failures.check("a conflict leaves its key unused",
                   bridge.call("apply", ctx(book.id), {"requestId": book.key, "edits": []}).ok)
    book.key += 0
    t_fmt = book.apply([{"op": "setFormat", "ref": "D1", "format": "0.0"}]).value["tx"]
    failures.expect("conflict on a cell formatted after baseTx",
                    book.apply([{"ref": "D1", "input": "1"}], baseTx=str(int(t_fmt) - 1)).code, "Conflict")
    failures.check("no conflict at the head", book.apply([{"ref": "D1", "input": "1"}], baseTx=head()).ok)
    base = head()
    book.apply([{"op": "insertRows", "ref": "50:50"}])
    refused = book.apply([{"ref": "Z1", "input": "1"}], baseTx=base)
    failures.expect("a structural change after baseTx conflicts", refused.code, "Conflict")
    if refused.code == "Conflict":
        failures.expect("structural flag", (details(refused) or {}).get("structural"), True)
    base = head()
    book.apply([{"ref": "Q1", "input": "1"}])
    failures.expect("a structural write conflicts when anything followed baseTx",
                    book.apply([{"op": "addSheet", "name": "Late"}], baseTx=base).code, "Conflict")
    failures.check("a structural write at the head", book.apply([{"op": "addSheet", "name": "Late"}], baseTx=head()).ok)
    base = head()
    book.apply([{"op": "defineName", "name": "Later", "scope": None, "definition": "=1"}])
    failures.expect("a name change after baseTx conflicts", book.apply([{"ref": "Z2", "input": "1"}], baseTx=base).code,
                    "Conflict")
    failures.expect("baseTx past the head", book.apply([{"ref": "A1", "input": "1"}],
                                                       baseTx=str(int(head()) + 1)).code, "InvalidRequest")
    base = head()
    book.apply([{"ref": f"H{i}", "input": str(i)} for i in range(1, 151)])
    refused = book.apply([{"ref": f"H{i}", "input": "0"} for i in range(1, 151)], baseTx=base)
    failures.expect("at most 100 conflicting cells listed",
                    len((refused.outcome or {}).get("details", {}).get("cells") or []) if refused.code == "Conflict" else refused.code,
                    100)
    # CanvasView §6.2: someone else changed the cell after my edit, so my undo is skipped.
    mine = book.apply([{"ref": "K1", "input": "mine"}])
    book.apply([{"ref": "K1", "input": "theirs"}])
    failures.expect("undo after someone else's edit is a Conflict",
                    book.apply(mine.value["previous"], baseTx=mine.value["tx"]).code, "Conflict")


def seeded(failures, bridge):
    """previous over seeded sessions, revertTo, and reads at past transactions."""
    mirror = Mirror()
    rng = random.Random(SEED + 7)
    try:
        generator = Generator(SEED + 200, mirror)
        book = Book(bridge)
        grids = {"0": read_grid(bridge, ctx(book.id))}
        for step in range(24):
            edits = [entry(op) for op in generator.batch()]
            before = read_grid(bridge, ctx(book.id))
            done = book.apply(edits)
            if not failures.check(f"seeded batch {step}", done.ok, done.describe()):
                return
            tx = done.value["tx"]
            previous = done.value["previous"]
            if previous is not None:
                undone = book.apply(previous, baseTx=tx)
                restored = read_grid(bridge, ctx(book.id))
                if not (undone.ok and restored == before):
                    failures.append(f"seeded batch {step} {short(edits, 300)}: undo does not restore: "
                                    f"{undone.describe() if not undone.ok else restored.diff(before)}")
                    return
                again = book.apply(edits)
                if not again.ok:
                    failures.append(f"seeded batch {step}: redo {again.describe()}")
                    return
                tx = again.value["tx"]
            grids[tx] = read_grid(bridge, ctx(book.id))
        head = book.call("head", {}).value["tx"]
        for tx, grid in grids.items():
            past = read_grid(bridge, ctx(book.id), at=tx)
            failures.check(f"read and inspect at tx {tx} equal what they answered then", past == grid,
                           past if isinstance(past, str) else past.diff(grid))
        failures.expect("read at a tx past the head",
                        book.call("read", {"ref": "A1", "at": str(int(head) + 1)}).code, "InvalidRequest")
        targets = rng.sample(sorted(grids, key=int), 4) + ["0", head]
        for tx in targets:
            reverted = bridge.call("revertTo", ctx(book.id), {"requestId": book.key + 1, "tx": tx})
            book.key += 1
            if not failures.check(f"revertTo {tx}", reverted.ok, reverted.describe()):
                continue
            failures.expect(f"revertTo {tx} value keys", sorted(reverted.value), ["changes", "diff", "previous", "tx"])
            now = read_grid(bridge, ctx(book.id))
            failures.check(f"revertTo {tx} restores tabs, names, inputs and formats", now == grids[tx],
                           now if isinstance(now, str) else now.diff(grids[tx]))
            if reverted.value.get("previous") is not None:
                back = book.apply(reverted.value["previous"], baseTx=reverted.value["tx"])
                failures.check(f"undoing revertTo {tx}", back.ok and read_grid(bridge, ctx(book.id)) ==
                               read_grid(bridge, ctx(book.id), at=str(int(reverted.value["tx"]) - 1)), back.describe())
        same = bridge.call("revertTo", ctx(book.id), {"requestId": book.key, "tx": "1"})
        failures.expect("revertTo retry with another tx", same.code, "RequestMismatch")
        base = book.call("head", {}).value["tx"]
        book.apply([{"ref": "A1", "input": "late"}])
        failures.expect("revertTo with a stale baseTx",
                        bridge.call("revertTo", ctx(book.id), {"requestId": book.key + 1, "tx": "0", "baseTx": base}).code,
                        "Conflict")
        failures.expect("revertTo past the head",
                        bridge.call("revertTo", ctx(book.id), {"requestId": book.key + 1, "tx": "999999"}).code,
                        "InvalidRequest")
        return book, grids
    finally:
        mirror.close()


def exports_and_volatile(failures, bridge):
    book = Book(bridge)
    book.apply([{"ref": "A1", "input": "=RAND()"}, {"ref": "B1", "input": "4"}, {"ref": "C1", "input": "=B1*2"}])
    first = book.call("read", {"ref": "A1:C1", "display": True, "formats": True, "formulas": True, "spills": True})
    book.apply([{"ref": "B1", "input": "5"}, {"op": "insertRows", "ref": "1:1"}])
    then = book.call("read", {"ref": "A1:C1", "display": True, "formats": True, "formulas": True, "spills": True, "at": "1"})
    if first.ok and then.ok:
        failures.expect("read at a past tx is bit for bit, volatile included",
                        {k: v for k, v in then.value.items() if k != "tx"}, {k: v for k, v in first.value.items() if k != "tx"})
        failures.expect("read at a past tx answers the head", then.value["tx"], "2")
    inspected = book.call("inspect", {"at": "0"})
    failures.expect("inspect at tx 0", inspected.value and {k: v for k, v in inspected.value.items() if k != "tx"},
                    {"sheets": [[1, "Sheet1"]], "names": []})
    exported = book.call("export", {"at": "1"})
    data = unbytes(exported.value.get("bytes")) if exported.ok else None
    if failures.check("export at a past tx", data and data[:4] == b"PK\x03\x04", exported.describe()):
        with Reference() as ref:
            handle = ref.ok({"op": "open", "clock_ms": "0", "seed": "1"}, data)["handle"]
            reopened = ref.ok({"op": "read", "handle": handle, "ref": "B1:C2", "limit": 10000, "formulas": True})
            failures.expect("export at tx 1 holds tx 1's cells", (reopened["formulas"], reopened["values"][0][0]),
                            ([[None, "=B1*2"], [None, None]], ["number", "4010000000000000"]))


def head_digest(failures):
    """head answers the identity row's digest; a revert to a non-volatile state gets its digest back."""
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        bridge, server = session(Path(tmp) / "run", state=state)
        try:
            book = Book(bridge)
            book.apply([{"ref": "A1", "input": "2"}, {"ref": "B1", "input": "=A1*3"}])
            first = book.call("head", {})
            failures.check("head keys", first.ok and sorted(first.value) == ["digest", "engine", "tx"], first.describe())
            book.apply([{"ref": "A1", "input": "5"}, {"op": "insertColumns", "ref": "A:A"}])
            moved = book.call("head", {}).value
            failures.check("the digest moves with the values", moved["digest"] != first.value["digest"])
            bridge.call("revertTo", ctx(book.id), {"requestId": book.key + 1, "tx": first.value["tx"]})
            back = book.call("head", {}).value
            failures.expect("revertTo restores the digest", back["digest"], first.value["digest"])
            failures.expect("head tx", back["tx"], "3")
        finally:
            server.stop()
        found = [p for p in databases(state) if "journal" in tables(p)]
        if not failures.check("one workbook database holds a journal", len(found) == 1, [p.name for p in found]):
            return
        (path,) = found
        with readonly(path) as db:
            stored = db.execute("SELECT tx, value_digest FROM identity").fetchall()
        failures.expect("head digest is the identity row's", stored, [(4, back["digest"])])


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        bridge, server = session(Path(tmp))
        try:
            for label, edits in KINDS:
                with failures.guard(f"undo {label}"):
                    undo_round_trip(failures, bridge, label, BASE, edits)
            book = Book(bridge)
            for column, last in (("A", 500), ("B", 100)):
                filled = book.apply([{"ref": f"{column}{i}", "input": str(i)} for i in range(1, last + 1)])
                failures.check(f"setup: fill {column}1:{column}{last}", filled.ok, filled.describe())
            big = book.apply([{"op": "deleteRows", "ref": "1:600"}])
            failures.check("deleting 600 rows holding 600 cells", big.ok, big.describe())
            failures.expect("previous is null past 500 entries", (big.value or {}).get("previous", "missing"), None)
            for label, check in (("conflicts", conflicts), ("seeded undo", seeded), ("exports and volatile", exports_and_volatile)):
                with failures.guard(label):
                    check(failures, bridge)
            bridge.observer.merge_into(failures)
        finally:
            server.stop()
    with failures.guard("head digest"):
        head_digest(failures)
    return failures.report("undo")


if __name__ == "__main__":
    sys.exit(main())
