"""A real storage write fault in the DO: what the product logs must be what became durable.

workerd runs with a soft RLIMIT_FSIZE at the current size of its largest state
file (SIGXFSZ ignored), so the next SQLite write fails with EFBIG. A keyed write
may then fail. Afterwards the limit is lifted and the client retries the same key.
Data: exactly one delta and receipt per key. Trace: a logged JournalAppend/Ack
must be durable, i.e. the run must conform to the spec. The model allows one
timeout/retry per run, used here by key 3, so the trace ends after that retry;
key 1's receipt is checked afterwards, outside the conformed trace.
"""

import json
import os
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from session import event, extract, fixture, require
from host import HERE, dump, journals
from run import WORKER  # noqa: F401  (fixture copies the built worker)
from client import decode, encode
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import volatile

ROOT = Path(__file__).resolve().parents[2]
KEY = "chiselkit.dev/requestId"


def post(url, message):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "MCP-Protocol-Version": "2025-06-18"}
    try:
        with urlopen(Request(url, data=encode(message), headers=headers), timeout=60) as reply:
            return reply.status, reply.read()
    except HTTPError as error:
        return error.code, error.read()


def keyed(wire, rid, units):
    return {"jsonrpc": "2.0", "id": wire, "method": "tools/call",
            "params": {"name": "book_lots", "arguments": {"units": units}, "_meta": {KEY: rid}}}


def result_bytes(body):
    require(b'"result":' in body, f"expected a result, got {body[:200]!r}")
    return body[body.index(b'"result":') + 9:body.rindex(b"}")]


def fsize(pid, soft):
    subprocess.run(["prlimit", f"--pid={pid}", f"--fsize={soft}:unlimited"], check=True)


def main(checker):
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        fixture(directory, "do")
        state = directory / "state"
        state.mkdir()
        shutil.copy(HERE / "config.capnp", directory)
        dump(directory / "host.json", {**volatile.HOST, "m7_trace": True})
        path = directory / "product.log"
        marks = []
        binary = shutil.which("workerd") or ROOT / "target/m6-tools/node_modules/.bin/workerd"
        with path.open("xb", buffering=0) as log:
            def observe(action, rid=0):
                marks.append((os.fstat(log.fileno()).st_size, event(action, rid)))

            read, write = os.pipe()
            # Python ignores SIGXFSZ; keep it ignored so EFBIG is an I/O error, not a kill.
            proc = subprocess.Popen([binary, "serve", "config.capnp", "-d", f"state={state}",
                                     "--control-fd", str(write)], pass_fds=(write,), cwd=directory,
                                    stdout=log, stderr=log, restore_signals=False)
            os.close(write)
            try:
                with os.fdopen(read, "rb") as control:
                    require(select.select([control], [], [], 30)[0], "workerd did not bind")
                    port = json.loads(control.readline())["port"]
                url = f"http://127.0.0.1:{port}/mcp/fault-book"
                post(url, {"jsonrpc": "2.0", "id": 0, "method": "initialize",
                           "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "m7-fault", "version": "1"}}})
                observe("Send", 1)
                status, body = post(url, keyed(1, 1, 9))
                first = result_bytes(body)
                fsize(proc.pid, max(f.stat().st_size for f in state.rglob("*") if f.is_file()))
                observe("Send", 3)
                fault, _ = post(url, keyed(2, 3, 8))
                fsize(proc.pid, "unlimited")
                require(fault != 200, "no write fault was injected; session is vacuous")
                observe("Timeout", 3)
                observe("Send", 3)
                status, body = post(url, keyed(3, 3, 8))
                result_bytes(body)
                cut = os.fstat(log.fileno()).st_size
                status, body = post(url, keyed(4, 1, 2))
                require(result_bytes(body) == first, "key 1 changed after the fault")
            finally:
                proc.terminate()
                proc.wait(timeout=10)
        (file, deltas), = journals(state)
        with sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True) as db:
            receipts = dict(db.execute("SELECT request_id, tx FROM receipts"))
        require([d["tx_id"] for d in deltas] == [1, 2, 3] and receipts == {1: 2, 3: 3},
                f"data after fault: journal {[d['tx_id'] for d in deltas]}, receipts {receipts}")
        raw = path.read_bytes()
        probe = [decode(line[3:]) for line in raw[cut:].splitlines() if line.startswith(b"M7 ")]
        require(probe == [event("Reuse", 1, 2), event("Ack", 1, 2)],
                f"key 1 receipt probe after the trace: {probe}")
        path.write_bytes(raw[:cut])
        events = extract(path, marks)
        actions = [(e["action"], e["state"]["rid"], e["state"]["tx"]) for e in events]
        print(f"write fault trace: {actions}")
        trace = directory / "fault.jsonl"
        trace.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events))
        rc = subprocess.run([checker, "conform", "-trace", trace, "-config", "spec/Receipt.cfg",
                             "spec/Workbook.tla"], cwd=ROOT).returncode
        sys.exit(f"write fault: everystate conform exit {rc}" if rc else 0)


if __name__ == "__main__":
    main(sys.argv[1])
