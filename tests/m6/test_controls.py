import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from host import HERE
from run import check_journals, expected_deltas
from volatile import HOST, RESTART, digest, values


class Controls(unittest.TestCase):
    def test_journal_rejects_missing_load_and_wrong_load_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            store = state / "m6-book"
            store.mkdir()
            history = expected_deltas([{"edits": [[1, 2, 2, "=RAND()"]]}, {"edits": [[1, 9, 5, "9"]]}], HOST)
            with sqlite3.connect(store / "example.sqlite") as db:
                db.execute("CREATE TABLE journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)")
                db.executemany("INSERT INTO journal VALUES (?,?)", [(i, json.dumps(r)) for i, r in enumerate(history, 1)])
            check_journals(state, [history])
            for wrong in [{**history[0], **HOST["edit"]}, {**history[0], "ops": []}]:
                with self.assertRaises(AssertionError):
                    check_journals(state, [[wrong, history[1]]])
            with self.assertRaises(AssertionError):
                check_journals(state, [[history[1]]])

    def test_load_is_not_first_update_or_restart_clock(self):
        self.assertEqual(values(HOST["load"], 1, 10)["as_of"], ["number", "40e61d8000000000"])
        self.assertEqual(values(HOST["load"], 1, 10)["sample"], ["number", "3fce162f91f45b88"])
        self.assertEqual(3, len({digest(h, tx, n) for h, tx, n in
                                 [(HOST["load"], 1, 4), (HOST["edit"], 2, 9), (RESTART["edit"], 3, 8)]}))

    def test_wasm_exports(self):
        required = ["facade_new", "facade_restore", "facade_tools", "facade_call"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "facade.wasm"
            for names, passed in [(required, True), (required + ["set_cell"], False), (required[1:], False)]:
                exports = bytes([len(names)]) + b"".join(bytes([len(n)]) + n.encode() + b"\0\0" for n in names)
                path.write_bytes(b"\0asm\1\0\0\0\1\4\1\x60\0\0\3\2\1\0\7" + bytes([len(exports)])
                                 + exports + b"\x0a\4\1\2\0\x0b")
                result = subprocess.run(["node", HERE / "exports.mjs", path], capture_output=True)
                self.assertEqual(result.returncode == 0, passed, result.stderr)
