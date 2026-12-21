"""Run the delivered Worker inside a separate workerd process; inspect closed DO databases."""

import json
import os
import select
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def dump(path, value):
    # Replace atomically: a CLI started just before may still be reading the previous file
    # (stdio and server both write host.json into one directory).
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(value, separators=(",", ":"), allow_nan=False))
    os.replace(partial, path)


@contextmanager
def server(directory, state, host):
    binary = shutil.which("workerd") or ROOT / "target/m6-tools/node_modules/.bin/workerd"
    state.mkdir(exist_ok=True)
    shutil.copy(HERE / "config.capnp", directory)
    dump(directory / "host.json", host)
    read, write = os.pipe()
    try:
        proc = subprocess.Popen(
            [binary, "serve", "config.capnp", "-d", f"state={state}", "--control-fd", str(write)],
            pass_fds=(write,), cwd=directory)
    finally:
        os.close(write)
    try:
        with os.fdopen(read, "rb") as control:
            if not select.select([control], [], [], 30)[0]:
                raise RuntimeError("workerd did not bind within 30s")
            event = json.loads(control.readline())
            assert event["event"] == "listen" and event["socket"] == "http", event
            yield f"http://127.0.0.1:{event['port']}"
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def journals(state):
    result = []
    for file in sorted((state / "m6-book").glob("*.sqlite")):
        if file.name == "metadata.sqlite":
            continue
        with sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True) as db:
            rows = db.execute("SELECT seq, delta FROM journal ORDER BY seq").fetchall()
        deltas = []
        for i, (seq, raw) in enumerate(rows, 1):
            delta = json.loads(raw)
            assert seq == i == delta["tx_id"], (seq, i)
            deltas.append(delta)
        result.append((file, deltas))
    return result


def journal_only(src, dest):
    """Reconstitute only the input journal, never cached values/snapshots or private DO KV."""
    for file, rows in journals(src):
        target = dest / file.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(target) as db:
            db.execute("CREATE TABLE journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)")
            db.executemany("INSERT INTO journal VALUES (?,?)",
                           ((row["tx_id"], json.dumps(row)) for row in rows))


def commitments(state):
    result = {}
    for file, _ in journals(state):
        with sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True) as db:
            (digest,), = db.execute("SELECT digest FROM state_commitment").fetchall()
        assert len(digest) == 64 and bytes.fromhex(digest).hex() == digest
        result[file.name] = digest
    assert len(set(result.values())) == 2, "unmodified and edited workbooks must differ"
    return result
