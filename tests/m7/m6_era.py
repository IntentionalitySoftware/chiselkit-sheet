"""Open M6-era workbooks under M7: a clean journal must upgrade; a damaged one must fail closed.

DO: a legacy Worker writes the M6 schema (journal + state_commitment, no receipts)
through workerd itself, then the M7 Worker opens it. Damaged variants: a gap, a
torn last delta at many offsets, seq not starting at 1, rows out of tx order, an
empty delta. Fail closed = no successful MCP reply and the journal unchanged.
CLI: an M6 journal (unkeyed rows only) torn at every byte offset must reopen at
the last whole row and then apply a keyed write exactly once.
"""

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from session import expected_deltas, fixture, journals, server, volatile, WORKER
from client import encode, decode
from host import dump
from run import CLI

BOOK = "m6book"
KEY = "chiselkit.dev/requestId"
LEGACY_WRITER = """
export class FacadeObject {
  constructor(ctx, env) { this.sql = ctx.storage.sql; this.fixture = typeof env.HOST === "string" ? JSON.parse(env.HOST) : env.HOST; }
  fetch() {
    this.sql.exec("CREATE TABLE journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
    this.sql.exec("CREATE TABLE state_commitment(digest TEXT NOT NULL)");
    for (const [seq, delta] of this.fixture.rows) this.sql.exec("INSERT INTO journal VALUES (?, ?)", seq, delta);
    this.sql.exec("INSERT INTO state_commitment VALUES (?)", "00");
    return new Response("ok");
  }
}
export default { fetch(req, env) { return env.FACADE.get(env.FACADE.idFromName("%s")).fetch(req); } }
""" % BOOK
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "m6-era", "version": "1"}}}


def keyed(wire, rid, units):
    params = {"name": "book_lots", "arguments": {"units": units}}
    if rid is not None:
        params["_meta"] = {KEY: rid}
    return {"jsonrpc": "2.0", "id": wire, "method": "tools/call", "params": params}


def post(url, message):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if message["method"] != "initialize":
        headers["MCP-Protocol-Version"] = "2025-06-18"
    try:
        with urlopen(Request(url, data=encode(message), headers=headers), timeout=30) as reply:
            return reply.status, reply.read()
    except HTTPError as error:
        return error.code, error.read()


def result(body):
    obj = decode(body)
    assert "result" in obj and not obj["result"].get("isError"), body[:300]
    return body[body.index(b'"result":') + 9:body.rindex(b"}")]


def sql_state(state):
    (file, _), = [(f, None) for f in sorted((state / "m6-book").glob("*.sqlite")) if f.name != "metadata.sqlite"]
    with closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT seq, delta FROM journal ORDER BY seq").fetchall()
        has = db.execute("SELECT 1 FROM sqlite_master WHERE name='receipts'").fetchall()
        receipts = db.execute("SELECT request_id, tx FROM receipts").fetchall() if has else []
    return rows, receipts


def seed(directory, rows):
    fixture(directory, "do")
    (directory / "worker.mjs").write_text(LEGACY_WRITER)
    with server(directory, directory / "state", {"rows": rows}) as url:
        with urlopen(url, timeout=10) as response:
            assert response.read() == b"ok"
    shutil.copyfile(WORKER / "dist/worker.mjs", directory / "worker.mjs")


def m6_rows():
    load = {"edits": volatile.BOOK["cells"]}
    writes = [{"edits": [[1, 9, 5, str(units)]]} for units in (7, 9)]
    return [json.dumps(row, separators=(",", ":")) for row in expected_deltas([load, *writes], volatile.HOST)]


def do_clean(directory):
    d = m6_rows()
    seed(directory, [(1, d[0]), (2, d[1]), (3, d[2])])
    state = directory / "state"
    with server(directory, state, volatile.RESTART) as base:
        url = f"{base}/mcp/{BOOK}"
        assert post(url, INIT)[0] == 200
        first = result(post(url, keyed(1, 1, 5))[1])
        assert result(post(url, keyed(2, 1, 6))[1]) == first
        result(post(url, keyed(3, None, 4))[1])
    with server(directory, state, volatile.HOST) as base:
        url = f"{base}/mcp/{BOOK}"
        assert result(post(url, keyed(4, 1, 2))[1]) == first, "receipt lost across restart"
    rows, receipts = sql_state(state)
    assert [s for s, _ in rows] == [1, 2, 3, 4, 5] and [r for _, r in rows[:3]] == d, rows[:3]
    assert receipts == [(1, 4)], receipts
    return "upgraded: tx 4 keyed, tx 5 unkeyed, receipt kept across restart"


def do_damaged(directory, rows, label):
    seed(directory, rows)
    state = directory / "state"
    before = sql_state(state)
    replies = []
    with server(directory, state, volatile.RESTART) as base:
        url = f"{base}/mcp/{BOOK}"
        for message in (INIT, keyed(1, 1, 5), keyed(2, None, 4), keyed(3, 1, 5)):
            replies.append(post(url, message))
    after = sql_state(state)
    ok = [(s, b[:120]) for s, b in replies if s == 200 and b'"result"' in b and b'"isError":true' not in b
          and b'"protocolVersion"' not in b]
    assert not ok, f"{label}: damaged M6 journal served a write: {ok}"
    assert after[0] == before[0] and not after[1], f"{label}: journal changed {before[0]} -> {after[0]} / {after[1]}"
    return f"{label}: fail closed, statuses {[s for s, _ in replies]}"


def cli_torn(directory):
    fixture(directory, "cli")
    dump(directory / "host.json", volatile.HOST)
    full = "".join(r + "\n" for r in m6_rows()).encode()
    whole = [i + 1 for i, b in enumerate(full) if b == 10]
    for cut in range(len(full) + 1):
        journal = directory / "journal.jsonl"
        journal.write_bytes(full[:cut])
        keep = max([w for w in whole if w <= cut], default=0)
        msgs = [INIT, keyed(1, 1, 5), keyed(2, 1, 6)]
        p = subprocess.run([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json", "--journal",
                            "journal.jsonl"], cwd=directory, input=b"".join(encode(m) + b"\n" for m in msgs),
                           capture_output=True, timeout=30)
        out = [decode(l) for l in p.stdout.splitlines() if l.strip()]
        lines = journal.read_bytes().splitlines(keepends=True)
        prefix = full[:keep]
        assert journal.read_bytes().startswith(prefix), f"cut {cut}: whole M6 rows rewritten"
        expect = max(keep and full[:keep].count(b"\n"), 1) + 1
        rows = [json.loads(l) for l in lines]
        assert [r["tx_id"] for r in rows] == list(range(1, expect + 1)), f"cut {cut}: txs {[r['tx_id'] for r in rows]}"
        assert [r.get("receipt", {}).get("request_id") for r in rows].count(1) == 1, f"cut {cut}: receipts"
        r1, r2 = [o for o in out if o.get("id") in (1, 2)]
        assert r1["result"] == r2["result"], f"cut {cut}: retry differs"
    return f"{len(full) + 1} cuts"


def main():
    d = m6_rows()
    torn_cuts = sorted({1, 2, len(d[2]) // 2, len(d[2]) - 2, len(d[2]) - 1} | set(range(0, len(d[2]), 37)))
    cases = [("clean", do_clean, None)]
    cases += [("gap", do_damaged, [(1, d[0]), (3, d[2])]),
              ("seq from 2", do_damaged, [(2, d[0]), (3, d[1]), (4, d[2])]),
              ("tx order swapped", do_damaged, [(1, d[0]), (2, d[2]), (3, d[1])]),
              ("empty delta", do_damaged, [(1, d[0]), (2, d[1]), (3, "")]),
              ("missing load", do_damaged, [(1, d[1]), (2, d[2])])]
    cases += [(f"torn last delta at {k}", do_damaged, [(1, d[0]), (2, d[1]), (3, d[2][:k])]) for k in torn_cuts]
    cases += [("cli torn at every offset", cli_torn, None)]
    failed = 0
    for label, fn, rows in cases:
        with tempfile.TemporaryDirectory() as name:
            try:
                note = fn(Path(name)) if rows is None else fn(Path(name), rows, label)
                print(f"PASS {label}: {note}", flush=True)
            except Exception as exc:
                failed += 1
                print(f"FAIL {label}: {type(exc).__name__}: {str(exc)[:500]}", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
