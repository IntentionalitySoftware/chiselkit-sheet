"""Synthetic controls for the observer only; never inputs to candidate conformance."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from session import check_observations, event, expected_deltas, extract, volatile
from session_policy import result_bytes
from session_atomic import commit_prefixes, materialize, wal_snapshot


class RecorderControls(unittest.TestCase):
    def test_wal_prefixes_include_intermediate_commits_not_partial_transactions(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            file = root / "control.sqlite"
            with closing(sqlite3.connect(file)) as writer, closing(sqlite3.connect(file)) as reader:
                writer.executescript("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; "
                                     "CREATE TABLE entries(id INTEGER, data BLOB)")
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT id FROM entries").fetchall(), [])
                base = file.read_bytes()
                start = wal_snapshot(file)
                for ident in (1, 2):
                    writer.execute("INSERT INTO entries VALUES (?, zeroblob(16384))", (ident,))
                    writer.commit()
                end = wal_snapshot(file)
            prefixes = list(commit_prefixes(start, end))
            self.assertEqual(len(prefixes), 3)
            self.assertGreater(end[1] - start[1], 2)
            for count, (frame, wal) in enumerate(prefixes):
                path = root / str(frame) / "recovered.sqlite"
                materialize(path, base, wal, frame)
                with closing(sqlite3.connect(path)) as db:
                    self.assertEqual(db.execute("SELECT id FROM entries ORDER BY id").fetchall(),
                                     [(i,) for i in range(1, count + 1)])
            frame, wal = prefixes[-1]
            with self.assertRaises((ValueError, sqlite3.DatabaseError)):
                materialize(root / "corrupt" / "db", base, wal[:-1] + bytes([wal[-1] ^ 1]), frame)

    def test_receipt_preserves_wire_bytes_not_the_rpc_envelope(self):
        raw = '{ "content": [{"text":"\\u0061,result: ☃"}], "x":1e+01 }'.encode()
        for left, right in [
            (b'{"id":2,"extra":{"result":false},"result":\n', b'}'),
            (b' \n{"result": ', b' , "jsonrpc":"2.0", "id":11}'),
        ]:
            self.assertEqual(result_bytes(left + raw + right), raw)
        self.assertNotEqual(result_bytes(b'{"result":{} }'), result_bytes(b'{"result":{ } }'))

    def test_driver_markers_are_not_product_events(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "product.log"
            path.write_text("unrelated workerd diagnostic\n")
            with self.assertRaisesRegex(ValueError, "missing product M7 logging"):
                extract(path, [(0, event("Send", 1))])
            path.write_text('M7 {"action":"Crash","state":{"rid":0,"tx":0}}\n')
            with self.assertRaisesRegex(ValueError, "not a product observation"):
                extract(path, [])

    def test_observation_cross_checks(self):
        script = [("LoadApply", 0, 1), ("LoadAppend", 0, 1), ("Send", 1, 0),
                  ("Apply", 1, 2), ("JournalAppend", 1, 2), ("Ack", 1, 2),
                  ("Timeout", 1, 0), ("Send", 3, 0), ("Apply", 3, 3),
                  ("JournalAppend", 3, 3), ("Ack", 3, 3), ("Crash", 0, 0), ("Restart", 0, 3),
                  ("Send", 1, 0), ("Reuse", 1, 2), ("Ack", 1, 2)]
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "product.log"
            marks = []
            with path.open("wb") as f:
                for action, rid, tx in script:
                    e = event(action, rid, tx)
                    if action in {"Send", "Timeout", "Crash"}:
                        marks.append((f.tell(), e))
                    else:
                        f.write(b"M7 " + json.dumps(e).encode() + b"\n")
            events = extract(path, marks)
        self.assertEqual(events, [event(*row) for row in script])
        before = expected_deltas([{"edits": volatile.BOOK["cells"]}, {"edits": [[1, 9, 5, "9"]]},
                                  {"edits": [[1, 9, 5, "8"]]}],
                                 volatile.HOST)
        after = list(before)
        first = volatile.values(volatile.HOST["edit"], 2, 15)
        intervening = volatile.values(volatile.HOST["edit"], 3, 14)
        replies = [(1, first), (3, intervening), (1, first)]
        check_observations(events, before, after, replies)
        duplicated = [*events[:-2], event("Apply", 1, 4), event("JournalAppend", 1, 4),
                      event("Ack", 1, 4)]
        duplicate_row = {**before[1], **volatile.RESTART["edit"], "tx_id": 4}
        duplicate_reply = volatile.values(volatile.RESTART["edit"], 4, 15)
        check_observations(duplicated, before, [*before, duplicate_row],
                           [*replies[:2], (1, duplicate_reply)])
        with self.assertRaisesRegex(ValueError, "physical journal"):
            check_observations(events, before, after + [after[-1]], replies)
        with self.assertRaisesRegex(ValueError, "MCP reply"):
            check_observations(events, before, after, [*replies[:2], (1, intervening)])
        with self.assertRaisesRegex(ValueError, "recovered journal head"):
            check_observations([e for e in events if e["action"] != "Restart"], before, after, replies)


if __name__ == "__main__":
    unittest.main()
