"""Shared helpers for the M9 durability gate (docs/contracts/m9.md §6): build the
unmodified production Worker once, run it in workerd, talk MCP over HTTP and read
the Durable Object's SQLite files after the process stops."""

import json
import os
import select
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests/m6"), str(ROOT / "tests/m3")]
CLI = ROOT / "target/release/engine-facade-cli"
WORKER = ROOT / "facade/worker"
HOST = {"load": {"clock_ms": 1704067200000, "seed": 73}, "edit": {"clock_ms": 1740787200000, "seed": 227},
        "audit": True, "m7_trace": True}
ROW_LIMIT = 8_000_000
REQUEST_ID = "chiselkit.dev/requestId"
_built = False


def build():
    """Build the engine-facade CLI and the production Worker (dist/) once per process."""
    global _built
    if not _built:
        subprocess.run(["cargo", "build", "--release", "-p", "engine-facade-cli"], check=True, cwd=ROOT)
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], check=True, cwd=WORKER)
        subprocess.run(["npm", "run", "build"], check=True, cwd=WORKER)
        _built = True


def generate(directory, book, spec, out="bundle.json"):
    """Run the generator; return (returncode, parsed last stderr line or None)."""
    (directory / "book.json").write_text(json.dumps(book))
    (directory / "app.facade.json").write_text(json.dumps(spec))
    (directory / out).unlink(missing_ok=True)
    result = subprocess.run([CLI, "generate", "--book", directory / "book.json", "--facade",
                             directory / "app.facade.json", "--out", directory / out, "--budget", "1000000"],
                            capture_output=True, text=True, timeout=600)
    error = None
    if result.returncode:
        try:
            error = json.loads(result.stderr.strip().splitlines()[-1])
        except (ValueError, IndexError):
            error = {"untyped": result.stderr[-300:]}
    return result.returncode, error


def stage(directory, host=HOST):
    """Copy the production Worker and the M9 observing entry next to bundle.json."""
    for name in ("worker.mjs", "facade.wasm"):
        shutil.copy(WORKER / "dist" / name, directory / name)
    for name in ("trap-entry.mjs", "config.capnp"):
        shutil.copy(HERE.parent / name, directory / name)
    (directory / "host.json").write_text(json.dumps(host, separators=(",", ":")))


@contextmanager
def server(directory, state, config="config.capnp", log=None):
    binary = shutil.which("workerd") or ROOT / "target/m6-tools/node_modules/.bin/workerd"
    state.mkdir(exist_ok=True)
    read, write = os.pipe()
    sink = open(log, "ab") if log else None
    try:
        proc = subprocess.Popen([binary, "serve", config, "-d", f"state={state}", "--control-fd", str(write)],
                                pass_fds=(write,), cwd=directory, stdout=sink, stderr=sink)
    finally:
        os.close(write)
    try:
        with os.fdopen(read, "rb") as control:
            if not select.select([control], [], [], 60)[0]:
                raise RuntimeError("workerd did not bind within 60s")
            event = json.loads(control.readline())
            assert event["event"] == "listen" and event["socket"] == "http", event
            yield f"http://127.0.0.1:{event['port']}"
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if sink:
            sink.close()


def post(url, method, params=None, path="/mcp/book", timeout=600):
    """One JSON-RPC request; returns (status, parsed body or raw text, seconds)."""
    message = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    request = Request(url + path, method="POST", data=json.dumps(message).encode(), headers={
        "accept": "application/json, text/event-stream", "content-type": "application/json"})
    start = time.perf_counter()
    try:
        with urlopen(request, timeout=timeout) as reply:
            status, raw = reply.status, reply.read().decode()
    except HTTPError as error:
        status, raw = error.code, error.read().decode()
    seconds = time.perf_counter() - start
    try:
        body = json.loads(raw)
    except ValueError:
        body = raw
    return status, body, seconds


def call(url, name, arguments, rid=None, path="/mcp/book"):
    params = {"name": name, "arguments": arguments}
    if rid is not None:
        params["_meta"] = {REQUEST_ID: rid}
    return post(url, "tools/call", params, path=path)


def stats(url):
    with urlopen(f"{url}/__m9/stats", timeout=30) as reply:
        return json.load(reply)


def databases(state, unique="m6-book"):
    return sorted(p for p in (state / unique).glob("*.sqlite") if p.name != "metadata.sqlite")


def tables(path):
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {n: db.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}


def largest_value(path):
    """Largest TEXT/BLOB value stored in any table (Durable Object SQLite refuses > 8 MB)."""
    biggest = (0, None)
    for name, rows in tables(path).items():
        for row in rows:
            for value in row:
                if isinstance(value, (str, bytes)):
                    size = len(value.encode() if isinstance(value, str) else value)
                    biggest = max(biggest, (size, name))
    return biggest


def typed(status, body, code, http=409):
    """A typed refusal: the documented HTTP status and a JSON body whose code is `code`."""
    return status == http and isinstance(body, dict) and body.get("code") == code


class Failures(list):
    def expect(self, label, got, want):
        if got != want:
            self.append(f"{label}: got {str(got)[:300]}, expected {str(want)[:300]}")

    def check(self, label, condition, detail=""):
        if not condition:
            self.append(f"{label}{': ' + str(detail)[:400] if detail else ''}")

    def report(self, name):
        for failure in self:
            print(f"M9 FAIL durable {name}: {failure}")
        print(f"M9 durable {name}: {len(self)} failures")
        return 1 if self else 0
