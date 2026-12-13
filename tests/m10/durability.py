"""M10 E1 durability (docs/contracts/m10.md §6): cold opens, snapshots used and
ignored, a journal that is never pruned, identity with EngineMismatch and
migration, receipts stored in parts, and the typed limits (request, cell text,
batch, read, nesting, result)."""

import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from common import (HOST, LIMITS, Failures, Observer, Workerd, build, contract, ctx, databases, journal, largest_value,
                    new_workbook, stage, tables)

ACTORS = [{"kind": "person", "id": "user_dana", "label": "Dana"},
          {"kind": "agent", "id": "agent_model", "label": "Model agent"},
          {"kind": "system", "id": "job_import", "label": "Import job"}]
WRITES = 150
BIG_TEXT = "=REPT(CHAR(1),32760)"


def writes(i):
    """Keyed write i: inputs in A, a formula over them in B, a running total in C1."""
    edits = [{"ref": f"A{i}", "input": str(i * 3 + 0.25)}, {"ref": f"B{i}", "input": f"=A{i}*2+SUM($A$1:A{i})"}]
    if i % 10 == 0:
        edits.append({"ref": "C1", "input": f"=SUM(B1:B{i})"})
    return edits


def apply(key, edits):
    return {"requestId": key, "edits": edits}


class Book:
    def __init__(self, root, name, host=HOST):
        self.directory = stage(root / name, host=host)
        self.state = self.directory / "state"
        self.observer = Observer(contract())

    def start(self, host=None, state=None):
        if host is not None:
            stage(self.directory, host=host)
        self.server = Workerd(self.directory, state or self.state)
        bridge = self.server.start()
        bridge.observer = self.observer
        return bridge

    def stop(self):
        self.server.stop()


def database(state):
    found = [p for p in databases(state) if "journal" in tables(p)]
    assert len(found) == 1, f"expected one workbook database in {state}, found {len(found)}"
    return found[0]


def picture(bridge, workbook):
    """Everything a client can read about the workbook (values, formulas, provenance, tabs)."""
    out = {}
    for method, payload in (("read", {"ref": "A1:C200", "formulas": True}), ("lastEdited", {"ref": "A1:C200"}),
                            ("inspect", {}), ("read", {"ref": "D1:D60"})):
        result = bridge.call(method, ctx(workbook), payload)
        out[f"{method} {payload.get('ref', '')}"] = result.outcome
    return out


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        book = Book(root, "durable")
        bridge = book.start()
        workbook = new_workbook()
        receipts = {}
        try:
            failures.check("create", bridge.call("create", ctx(workbook), {}).ok)
            for i in range(1, WRITES + 1):
                result = bridge.call("apply", ctx(workbook, actor=ACTORS[i % 3]), apply(i, writes(i)))
                if not result.ok:
                    failures.append(f"write {i}: {result.describe()}")
                    break
                if i in (1, 64, 65, 100, WRITES):
                    receipts[i] = result.json
            # An acknowledgement over one stored value (about 8.6 MB) and within 10 MiB.
            big = bridge.call("apply", ctx(workbook), apply(500, [{"ref": f"D{r}", "input": BIG_TEXT} for r in range(1, 45)]))
            failures.check("an 8.6 MB acknowledgement commits", big.ok, big.describe())
            if big.ok:
                size = len(big.json.encode())
                failures.check("the big acknowledgement is over one stored value and within the bound",
                               LIMITS["maxStoredValueBytes"] < size <= LIMITS["maxResultBytes"], size)
                receipts[500] = big.json
                failures.expect("its retry answers identical bytes",
                                bridge.call("apply", ctx(workbook), apply(500, [{"ref": f"D{r}", "input": BIG_TEXT}
                                                                                for r in range(1, 45)])).json, big.json)
            # Over 10 MiB: refused before anything is written, and so is its retry.
            huge = [{"ref": f"E{r}", "input": BIG_TEXT} for r in range(1, 57)]
            for attempt in (1, 2):
                result = bridge.call("apply", ctx(workbook), apply(501, huge))
                failures.expect(f"an 11 MB acknowledgement (attempt {attempt})", result.code, "ResultTooLarge")
            live = picture(bridge, workbook)
            head = (bridge.call("read", ctx(workbook), {"ref": "A1"}).value or {}).get("tx")
            failures.expect("head after the writes", head, str(WRITES + 1))
        finally:
            book.stop()
        expected_rows = WRITES + 3
        db = database(book.state)
        rows = journal(db)
        failures.expect("journal: one row per committed transaction, never pruned", [s for s, _ in rows],
                        list(range(1, expected_rows)))
        for seq, delta in rows[1:]:
            parsed = json.loads(delta)
            key = seq - 1
            want = writes(key) if key <= WRITES else [{"ref": f"D{r}", "input": BIG_TEXT} for r in range(1, 45)]
            if not (parsed.get("tx_id") == str(seq - 1) and parsed.get("edits") == want and parsed.get("version") == 1
                    and parsed.get("clock_ms") == HOST["edit"]["clock_ms"] and parsed.get("seed") == HOST["edit"]["seed"]):
                failures.append(f"journal row {seq} is not the M8 delta of tx {seq - 1}: {delta[:200]}")
                break
        everything = tables(db)
        snapshots = everything.get("snapshots", [])
        failures.check("snapshots exist", snapshots, sorted(everything))
        newest = max((row[0] for row in snapshots), default=0)
        failures.check("a snapshot at least every 64 rows", newest >= len(rows) - LIMITS["snapshotEvery"],
                       (newest, len(rows)))
        identity = everything.get("identity", [])
        failures.check("one identity row at the head", len(identity) == 1 and len(rows) in identity[0], identity)
        size, where = largest_value(db)
        failures.check("every stored value is at most 8,000,000 bytes", size <= LIMITS["maxStoredValueBytes"], (size, where))

        # Cold open: same values, provenance and receipts; nothing appended.
        bridge = book.start()
        try:
            failures.expect("cold open answers the committed state", picture(bridge, workbook), live)
            for key, text in receipts.items():
                edits = writes(key) if key <= WRITES else [{"ref": f"D{r}", "input": BIG_TEXT} for r in range(1, 45)]
                failures.expect(f"key {key} after a cold open", bridge.call("apply", ctx(workbook), apply(key, edits)).json,
                                text)
        finally:
            book.stop()
        failures.expect("retries after a cold open appended nothing", len(journal(db)), len(rows))

        def variant(name, change):
            state = root / name
            shutil.copytree(book.state, state)
            with sqlite3.connect(database(state)) as handle:
                change(handle)
            return state

        # The snapshot is used: a pre-snapshot row is not replayed.
        def tamper(handle):
            (delta,) = handle.execute("SELECT delta FROM journal WHERE seq = 2").fetchone()
            parsed = json.loads(delta)
            parsed["edits"][0]["input"] = "777"
            handle.execute("UPDATE journal SET delta = ? WHERE seq = 2", (json.dumps(parsed, separators=(",", ":")),))
        for name, change, label in (
                ("tampered", tamper, "a cold open replays only the rows after the newest snapshot"),
                ("zeroed", lambda h: h.execute("UPDATE snapshot_parts SET bytes = zeroblob(length(bytes))"),
                 "a zeroed snapshot is ignored"),
                ("other-release", lambda h: h.execute("UPDATE snapshots SET engine = 'chiselkit-sheet-0.0.0-other'"),
                 "another release's snapshot is ignored"),
                ("dropped", lambda h: (h.execute("DELETE FROM snapshot_parts"), h.execute("DELETE FROM snapshots")),
                 "no snapshot: full replay")):
            state = variant(name, change)
            bridge = book.start(state=state)
            try:
                failures.expect(label, picture(bridge, workbook), live)
            finally:
                book.stop()

        # EngineMismatch: every method refuses and nothing is written, until the host migrates.
        state = variant("mismatch", lambda h: h.execute("UPDATE identity SET value_digest = ?", ("0" * 64,)))
        before = tables(database(state))
        bridge = book.start(state=state)
        try:
            for method, payload in (("create", {}), ("open", {"format": "csv", "bytes": {"$bytes": "MQo="}}),
                                    ("inspect", {}), ("resolve", {"ref": "A1"}), ("read", {"ref": "A1"}),
                                    ("apply", apply(1, writes(1))), ("apply", apply(9000, [{"ref": "Z1", "input": "1"}])),
                                    ("export", {}), ("lastEdited", {"ref": "A1"})):
                failures.expect(f"EngineMismatch: {method}", bridge.call(method, ctx(workbook), payload).code,
                                "EngineMismatch")
        finally:
            book.stop()
        failures.check("EngineMismatch wrote nothing", tables(database(state)) == before)
        # Destroy never needs the engine: an EngineMismatch workbook can still be erased.
        erased = variant("mismatch-destroy", lambda h: h.execute("UPDATE identity SET value_digest = ?", ("0" * 64,)))
        bridge = book.start(state=erased)
        try:
            gone = bridge.call("destroy", ctx(workbook), {})
            failures.check("destroy of an EngineMismatch workbook", gone.ok, gone.describe())
            failures.expect("then it is Deleted", bridge.call("read", ctx(workbook), {"ref": "A1"}).code, "Deleted")
        finally:
            book.stop()
        bridge = book.start(host={**HOST, "migrate": ["engine"]}, state=state)
        try:
            failures.expect("migrated values", picture(bridge, workbook), live)
            failures.expect("a key after migration", bridge.call("apply", ctx(workbook), apply(1, writes(1))).json,
                            receipts[1])
            after = bridge.call("apply", ctx(workbook), apply(9000, [{"ref": "Z1", "input": "1"}]))
            failures.expect("writes continue at the next tx", (after.value or {}).get("tx"), str(len(rows)))
        finally:
            book.stop()
            stage(book.directory, host=HOST)
        migrated = tables(database(state))
        moves = migrated.get("migrations", [])
        failures.check("one engine migration row", len(moves) == 1 and "engine" in moves[0] and "0" * 64 in moves[0], moves)
        failures.check("identity rewritten", migrated.get("identity") and "0" * 64 not in migrated["identity"][0],
                       migrated.get("identity"))
        failures.expect("migration kept every journal row", len(migrated.get("journal", [])), len(rows) + 1)

        limits(failures, root)
        book.observer.merge_into(failures)
    return failures.report("durability")


def exact_size(key, total):
    """An apply input whose JSON.stringify is exactly `total` UTF-8 bytes."""
    count = total // 32000 + 1
    payload = {"requestId": key, "edits": [{"ref": f"F{row}", "input": ""} for row in range(1, count + 1)]}
    size = lambda: len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    remaining = total - size()
    for i, item in enumerate(payload["edits"]):
        share = remaining // (count - i)
        item["input"] = "x" * share
        remaining -= share
    assert size() == total and all(len(e["input"]) <= LIMITS["maxCellText"] for e in payload["edits"]), size()
    return payload


def limits(failures, root):
    book = Book(root, "limits")
    bridge = book.start()
    workbook = new_workbook()
    try:
        failures.check("create", bridge.call("create", ctx(workbook), {}).ok)
        head = lambda: (bridge.call("read", ctx(workbook), {"ref": "A1"}).value or {}).get("tx")
        text = "x" * LIMITS["maxCellText"]
        failures.check("32,767 characters are accepted",
                       bridge.call("apply", ctx(workbook), apply(1, [{"ref": "A1", "input": text}])).ok)
        failures.expect("and read back whole", (bridge.call("read", ctx(workbook), {"ref": "A1"}).value or {}).get("values"),
                        [[["text", text]]])
        tx = head()
        for label, payload, code in (
                ("32,768 characters", apply(2, [{"ref": "A2", "input": text + "x"}]), "CellTooLong"),
                ("501 edits", apply(3, [{"ref": "A3", "input": "1"}] * 501), "BatchLimitExceeded"),
                ("nesting past 64", apply(4, [{"ref": "A4", "input": "=" + "ABS(" * 70 + "1" + ")" * 70}]),
                 "FormulaNestingExceeded"),
                ("a request one byte over 1 MiB", exact_size(5, LIMITS["maxRequestBytes"] + 1), "RequestTooLarge")):
            result = bridge.call("apply", ctx(workbook), payload)
            failures.expect(f"limit: {label}", result.code, code)
        failures.expect("refusals used no transaction", head(), tx)
        at_limit = bridge.call("apply", ctx(workbook), exact_size(6, LIMITS["maxRequestBytes"]))
        failures.check("a request of exactly 1 MiB is accepted", at_limit.ok, at_limit.describe())
        failures.expect("a 1 MiB reference is RequestTooLarge",
                        bridge.call("read", ctx(workbook), {"ref": "A" * (LIMITS["maxRequestBytes"] + 10)}).code,
                        "RequestTooLarge")
        failures.expect("a 1 MiB resolve is RequestTooLarge",
                        bridge.call("resolve", ctx(workbook), {"ref": "Z" * (LIMITS["maxRequestBytes"] + 10)}).code,
                        "RequestTooLarge")
        failures.expect("read over 10,000 cells", bridge.call("read", ctx(workbook), {"ref": "A1:CV101"}).code,
                        "ReadLimitExceeded")
        failures.expect("read limit 10,001", bridge.call("read", ctx(workbook), {"ref": "A1", "limit": 10001}).code,
                        "InvalidRequest")
        failures.expect("read limit 0", bridge.call("read", ctx(workbook), {"ref": "A1", "limit": 0}).code, "InvalidRequest")
        # A read whose value would be over 10 MiB.
        for key, rows in ((10, range(1, 31)), (11, range(31, 61))):
            result = bridge.call("apply", ctx(workbook), apply(key, [{"ref": f"H{r}", "input": BIG_TEXT} for r in rows]))
            failures.check(f"big text batch {key}", result.ok, result.describe())
        failures.expect("a read over 10 MiB", bridge.call("read", ctx(workbook), {"ref": "H1:H60"}).code, "ResultTooLarge")
        small = bridge.call("read", ctx(workbook), {"ref": "H1:H30"})
        failures.check("a read within 10 MiB", small.ok, small.describe())
        failures.check("lastEdited of the same cells is small", bridge.call("lastEdited", ctx(workbook), {"ref": "H1:H60"}).ok)
    finally:
        book.stop()
    size, where = largest_value(database(book.state))
    failures.check("limits: every stored value is at most 8,000,000 bytes", size <= LIMITS["maxStoredValueBytes"],
                   (size, where))
    book.observer.merge_into(failures)


if __name__ == "__main__":
    sys.exit(main())
