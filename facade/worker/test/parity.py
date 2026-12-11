"""Differential transport test: the same raw messages over rmcp stdio and the
workerd Durable Object must get byte-identical answers and journals.

Run from the repository root after building both hosts:
    cargo build --release -p engine-facade-cli
    (cd facade/worker && npm ci && npm run build)
    python3 -B facade/worker/test/parity.py
"""

import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/m6"))
from host import journals, server  # noqa: E402

CLI = ROOT / "target/release/engine-facade-cli"
DIST = ROOT / "facade/worker/dist"
HOST = {"audit": True, "load": {"clock_ms": 1704067200000, "seed": 73},
        "edit": {"clock_ms": 1740787200000, "seed": 227}}
MAX_MESSAGE = 1 << 20

BOOK = {
    "sheets": [[1, "Sheet1"]],
    "names": [["Units", "Sheet1!$D$4"], ["Count", "Sheet1!$D$5"], ["Note", "Sheet1!$D$6"], ["Flag", "Sheet1!$D$7"]],
    "cells": [[1, 1, 1, "Quantity"], [1, 1, 2, "=D4"], [1, 2, 1, "Lots"], [1, 2, 2, "=D5"],
              [1, 3, 1, "Memo"], [1, 3, 2, "=D6"], [1, 4, 1, "Switch"], [1, 4, 2, "=D7"],
              [1, 5, 1, "Scaled"], [1, 5, 2, "=D4*D5"],
              [1, 4, 4, "1"], [1, 5, 4, "2"], [1, 6, 4, "x"], [1, 7, 4, "TRUE"]],
}
OUTPUTS = {"quantity": ["k", 1, "Quantity"], "lots": ["k", 1, "Lots"], "memo": ["k", 1, "Memo"],
           "switch": ["k", 1, "Switch"], "scaled": ["k", 1, "Scaled"]}


def tool(name, props, writes):
    return {"name": name, "description": name.replace("_", " "),
            "inputSchema": {"type": "object", "properties": props, "required": list(props),
                            "additionalProperties": False},
            "writes": writes, "outputs": OUTPUTS}


SPEC = {"tools": [
    tool("set_units", {"units": {"type": "number"}}, {"units": ["n", "Units", 0, 0]}),
    tool("set_count", {"count": {"type": "integer"}}, {"count": ["n", "Count", 0, 0]}),
    tool("set_note", {"note": {"type": "string"}}, {"note": ["n", "Note", 0, 0]}),
    tool("set_flag", {"flag": {"type": "boolean"}}, {"flag": ["n", "Flag", 0, 0]}),
    tool("read_all", {}, {}),
]}


def request(i, method, params=None):
    message = {"jsonrpc": "2.0", "id": i, "method": method}
    if params is not None:
        message["params"] = params
    return json.dumps(message, separators=(",", ":"))


def call(i, name, raw_arguments):
    return ('{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"%s","arguments":%s}}'
            % (i, name, raw_arguments))


def corpus():
    yield request(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "parity", "version": "1"}})
    yield '{"jsonrpc":"2.0","method":"notifications/initialized"}'
    yield request(2, "ping")
    yield request(3, "tools/list")
    i = 10
    numbers = ["-0.0", "-0", "0.0", "5e-324", "2.2250738585072009e-308", "1e-320", "-1e-320",
               "9007199254740993", "9007199254740992.0", "1.7976931348623157e308",
               "-1.7976931348623157e308", "1e400", "-1e400", "1e-400", "0.1", "1e21", "1E+2",
               "123456789012345678901234567890", "-9223372036854775809", "18446744073709551616",
               "0.30000000000000004", "\"1\"", "null", "true", "[1]"]
    for raw in numbers:
        i += 1
        yield call(i, "set_units", '{"units":%s}' % raw)
    for raw in ["9007199254740993", "1.0", "1.5", "1e2", "-0", "-0.0"]:
        i += 1
        yield call(i, "set_count", '{"count":%s}' % raw)
    strings = [r'"\ud800"', r'"\udc00"', r'"a\ud800b"', r'"\ud83d\ude00"', '"\U0001F600 \U0001D11E"',
               r'"\u0000"', r'"tab\there"', '"=1+1"', "\"'quoted\"", '"' + "x" * 100_000 + '"',
               '"' + "\u00e9" * 50_000 + '"', r'"\/"', '""']
    for raw in strings:
        i += 1
        yield call(i, "set_note", '{"note":%s}' % raw)
    for raw in ["true", "false", "1", "\"TRUE\""]:
        i += 1
        yield call(i, "set_flag", '{"flag":%s}' % raw)
    for depth in [5, 127, 128, 129, 1000, 100_000]:
        i += 1
        yield call(i, "set_units", '{"units":%s1%s}' % ("[" * depth, "]" * depth))
        i += 1
        yield call(i, "set_units", '{"units":%s}' % ('{"a":' * depth + "1" + "}" * depth))
    for name in ["quantity", "scaled", "memo", "A1", "nope"]:
        i += 1
        yield call(i, "trace_cell", '{"kpi":"%s"}' % name)
    i += 1
    yield call(i, "read_all", "{}")
    for name, raw in [("set_cell", '{"sheet":1,"row":1,"col":1,"value":"1"}'), ("apply_batch", "{}"),
                      ("trace_cell", '{"kpi":"quantity","cell":"A1"}'), ("set_units", '{"units":1,"cell":"A1"}'),
                      ("set_units", "{}"), ("set_units", "null"), ("set_units", "[]"), ("read_all", '"x"')]:
        i += 1
        yield call(i, name, raw)
    i += 1
    yield '{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"read_all"}}' % i
    i += 1
    yield '{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"read_all","arguments":{},"_meta":{"progressToken":7}}}' % i
    yield '{"jsonrpc":"2.0","id":"str","method":"tools/list","params":{"cursor":"c"}}'
    for method in ["set_cell", "resources/list", "prompts/list", "logging/setLevel", "completion/complete",
                   "server/discover", "tasks/get", "notifications/initialized"]:
        i += 1
        yield request(i, method, {})
    for raw in ["{not json", "[", "", "   ", "[]", '[{"jsonrpc":"2.0","id":1,"method":"ping"}]', "42", '"x"',
                '{"jsonrpc":"2.0","id":null,"method":"ping"}', '{"jsonrpc":"2.0","id":1.5,"method":"ping"}',
                '{"jsonrpc":"2.0","id":{},"method":"ping"}', '{"jsonrpc":"1.0","id":5,"method":"ping"}',
                '{"id":6,"method":"ping"}', '{"jsonrpc":"2.0","id":7}', '{"jsonrpc":"2.0","id":8,"method":1}',
                '{"jsonrpc":"2.0","id":9,"result":{}}', '{"jsonrpc":"2.0","method":"notifications/x","params":"\\ud800"}',
                '{"jsonrpc":"2.0","id":1e400,"method":"ping"}', '{"jsonrpc":"2.0","id":10,"method":"ping","params":[]}',
                '{"jsonrpc":"2.0","id":11,"method":"initialize","params":{}}',
                '{"jsonrpc":"2.0","id":12,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"old","version":"0"}}}',
                b'{"jsonrpc":"2.0","id":13,"method":"ping","params":{"s":"\xff"}}',
                '{"jsonrpc":"2.0","id":14,"method":"ping","params":{"s":"' + "y" * (MAX_MESSAGE + 10) + '"}}']:
        yield raw
    yield request(99, "tools/call", {"name": "read_all", "arguments": {}})


class Stdio:
    def __init__(self, directory):
        self.proc = subprocess.Popen([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                                      "--journal", "journal.jsonl"],
                                     cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.buffer = b""

    def line(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.proc.stdout], [], [], remaining)[0]:
                return None
            chunk = os.read(self.proc.stdout.fileno(), 1 << 20)
            if not chunk:
                return None
            self.buffer += chunk
        line, _, self.buffer = self.buffer.partition(b"\n")
        return line

    def exchange(self, raw):
        self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()
        # A message without an answer is followed by a ping whose answer must come next.
        self.proc.stdin.write(b'{"jsonrpc":"2.0","id":"probe","method":"ping"}\n')
        self.proc.stdin.flush()
        first = self.line(60)
        if first == b'{"jsonrpc":"2.0","id":"probe","result":{}}':
            return None
        second = self.line(60)
        assert second == b'{"jsonrpc":"2.0","id":"probe","result":{}}', second
        return first


def http(url, raw):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    try:
        with urlopen(Request(url, data=raw, headers=headers), timeout=60) as reply:
            body = reply.read()
            if reply.status == 202:
                assert body == b"", body
                return None
            assert reply.status == 200 and reply.headers.get_content_type() == "application/json"
            return body
    except HTTPError as e:
        raise AssertionError(f"HTTP {e.code}: {e.read()[:200]}")


def main():
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        for f, value in [("book.json", BOOK), ("app.facade.json", SPEC), ("host.json", HOST)]:
            (directory / f).write_text(json.dumps(value))
        subprocess.run([CLI, "generate", "--book", "book.json", "--facade", "app.facade.json",
                        "--out", "bundle.json", "--budget", "1000000"], cwd=directory, check=True)
        for f in ["worker.mjs", "facade.wasm"]:
            shutil.copy(DIST / f, directory)
        stdio = Stdio(directory)
        compared = answered = 0
        try:
            with server(directory, directory / "state", HOST) as base:
                url = base + "/mcp/parity"
                for message in corpus():
                    raw = message if isinstance(message, bytes) else message.encode()
                    over_stdio, over_http = stdio.exchange(raw), http(url, raw)
                    compared += 1
                    if over_stdio != over_http:
                        print("DIVERGENCE on", raw[:160])
                        print("  stdio:", None if over_stdio is None else over_stdio[:400])
                        print("  http: ", None if over_http is None else over_http[:400])
                        return 1
                    answered += over_stdio is not None
                    if "--show" in sys.argv:
                        print(raw[:110], "=>", None if over_stdio is None else over_stdio[:230])
        finally:
            stdio.proc.stdin.close()
            stdio.proc.wait(timeout=30)
        stdio_journal = (directory / "journal.jsonl").read_bytes().decode().splitlines()
        (store, rows), = journals(directory / "state")
        import sqlite3
        with sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True) as db:
            do_journal = [d for _, d in db.execute("SELECT seq, delta FROM journal ORDER BY seq")]
        assert stdio_journal == do_journal, "journals differ"
        print(f"parity OK: {compared} messages ({answered} answered) byte-identical over stdio and workerd; "
              f"{len(do_journal)} journal rows identical")
    return 0


if __name__ == "__main__":
    sys.exit(main())
