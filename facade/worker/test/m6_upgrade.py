"""Run after scripts/m7-session.sh --build: reopen a receipt-less M6 SQLite workbook."""

import json
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests/m7"))
from session import check_digest, do_session, exact, expected_deltas, fixture, journals, server, volatile, WORKER
from session_policy import receipt


# Seed a real workerd object under the original namespace using only the M6 schema.
LEGACY_WRITER = """
export class FacadeObject {
  constructor(ctx, env) { this.sql = ctx.storage.sql; this.fixture = JSON.parse(env.HOST); }
  fetch() {
    this.sql.exec("CREATE TABLE journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
    this.sql.exec("CREATE TABLE state_commitment(digest TEXT NOT NULL)");
    for (const [seq, delta] of this.fixture.rows) this.sql.exec("INSERT INTO journal VALUES (?, ?)", seq, delta);
    this.sql.exec("INSERT INTO state_commitment VALUES (?)", this.fixture.digest);
    return new Response("ok");
  }
}
export default { fetch(req, env) { return env.FACADE.get(env.FACADE.idFromName("session-book")).fetch(req); } }
"""


def disk_rows(file):
    with closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT seq, delta FROM journal ORDER BY seq").fetchall()


def upgrade(directory):
    fixture(directory, "do")
    load = {"edits": volatile.BOOK["cells"]}
    writes = [{"edits": [[1, 9, 5, str(units)]]} for units in (7, 9, 8)]
    expected = expected_deltas([load, *writes], volatile.HOST)
    old = [(row["tx_id"], json.dumps(row, separators=(",", ":"))) for row in expected[:2]]
    for row in expected[2:]:
        row.update(volatile.RESTART["edit"])

    worker = directory / "worker.mjs"
    worker.write_text(LEGACY_WRITER)
    state = directory / "state"
    with server(directory, state, {"rows": old, "digest": volatile.digest(volatile.HOST["edit"], 2, 7)}) as url:
        with urlopen(url, timeout=10) as response:
            assert response.read() == b"ok"
    (file, _), = journals(state)
    assert disk_rows(file) == old
    with closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='receipts'").fetchall()
    check_digest(directory, volatile.HOST["edit"], 2, 7)

    shutil.copyfile(WORKER / "dist/worker.mjs", worker)
    with do_session(directory, volatile.RESTART, None) as client:
        client.initialize()
        exact(client.success("review_lots_0", {}), volatile.values(volatile.HOST["edit"], 2, 13), "M6 head")
        keyed, original = receipt(client, 501)
        exact(keyed, volatile.values(volatile.RESTART["edit"], 3, 15), "first keyed M7 write")
        live = client.success("book_lots", {"units": 8})
        exact(live, volatile.values(volatile.RESTART["edit"], 4, 14), "unkeyed M7 write")
    upgraded = disk_rows(file)
    assert upgraded[:2] == old, "upgrade rewrote old M6 journal bytes"
    exact([json.loads(raw) for _, raw in upgraded], expected, "upgraded journal")

    with do_session(directory, volatile.HOST, None) as client:
        client.initialize()
        exact(client.success("review_lots_0", {}), live, "replayed unkeyed write")
        cached, retry = receipt(client, 777)
        exact(cached, keyed, "retained keyed write")
        assert retry == original, "retry changed acknowledgement bytes"
        exact(client.success("review_lots_0", {}), live, "retry did not rewind M7 head")
    assert disk_rows(file) == upgraded, "restarting or retrying rewrote the journal"
    check_digest(directory, volatile.RESTART["edit"], 4, 8)
    print(f"M6 rows 1,2 unchanged; M7 keyed tx 3 ({len(retry)} receipt bytes) and unkeyed tx 4 survived restart")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        upgrade(Path(tmp))
