"""Differential transport test: the same raw messages over rmcp stdio and the
workerd Durable Object must get byte-identical answers and journals.

Run from the repository root after building both hosts:
    cargo build --release -p engine-facade-cli
    (cd facade/worker && npm ci && npm run build)
    python3 -B facade/worker/test/parity.py

A second phase loads a RAND workbook with full-width u64 host seeds (2^53+1,
2^63, 2^64-1) on both hosts, edits it, restarts both from their journals and
edits again: every answer and journal row must match, and each journal row
must record its seed's exact decimal text.
"""

import json
import struct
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
from volatile import num, draw  # noqa: E402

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
    tool("set_limited", {"count": {"type": "integer", "exclusiveMaximum": 2**53 + 1,
                                   "minimum": -2**63}}, {"count": ["n", "Count", 0, 0]}),
    tool("set_choice", {"count": {"type": "integer", "enum": [2**53 + 1, 2**64 - 1, -2**63]}},
         {"count": ["n", "Count", 0, 0]}),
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
               "0.30000000000000004", "\"1\"", "null", "true", "[1]", "0.5", "1e-7", "1e+21",
               "-9.223372036854776e18", "-9.223372036854775808e18", "0.1000000000000000000001",
               "0.1000000000000000055511151231257827021181583404541015625", "2.225073858507201e-308",
               "0e99999999999999999999", "-0e-99999999999999999999", "1e-99999999999999999999"]
    for raw in numbers:
        i += 1
        yield call(i, "set_units", '{"units":%s}' % raw)
    for raw in ["9007199254740993", "1.0", "1.5", "1e2", "-0", "-0.0"]:
        i += 1
        yield call(i, "set_count", '{"count":%s}' % raw)
    exact = ["9007199254740992", "9007199254740992.0", "9.007199254740992e15", "9007199254740993",
             "9007199254740993.0", "9007199254740991", "-0", "-9223372036854775808", "-9223372036854775809",
             "-9.223372036854775808e18", "18446744073709551615", "1.8446744073709552e19", "1e3", "1e+21",
             "-9.223372036854776e18", "1.5", "0e99999999999999999999", "1e-99999999999999999999"]
    for name in ["set_limited", "set_choice"]:
        for raw in exact:
            i += 1
            yield call(i, name, '{"count":%s}' % raw)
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
                '{"jsonrpc":"2.0","id":14,"method":"ping","params":{"s":"' + "y" * (MAX_MESSAGE + 10) + '"}}',
                '{"jsonrpc":"2.0","id":15,"method":"ping","params":{"s":"' + "z" * (16 * MAX_MESSAGE) + '"}}']:
        yield raw
    yield request(99, "tools/call", {"name": "read_all", "arguments": {}})


RAND_BOOK = {
    "sheets": [[1, "Sheet1"]],
    "names": [["Units", "Sheet1!$D$4"]],
    "cells": [[1, 1, 1, "Sample"], [1, 1, 2, "=RAND()"], [1, 2, 1, "Units"], [1, 2, 2, "=D4"],
              [1, 4, 4, "1"]],
}
RAND_OUTPUTS = {"sample": ["k", 1, "Sample"], "units": ["k", 1, "Units"]}
RAND_SPEC = {"tools": [
    {**tool("set_units", {"units": {"type": "number"}}, {"units": ["n", "Units", 0, 0]}), "outputs": RAND_OUTPUTS},
    {**tool("read_sample", {}, {}), "outputs": RAND_OUTPUTS},
    {**tool("read_units", {}, {}), "outputs": {"units": RAND_OUTPUTS["units"]}},
]}

ZONES = ["America/Vancouver", "Africa/Casablanca", "America/New_York", "Australia/Lord_Howe",
         "Pacific/Chatham", "America/Santiago", "Europe/London", "Asia/Kolkata", "America/Sao_Paulo"]
ZONE_BOOK = {
    "sheets": [[1, "Sheet1"]],
    "names": [["Units", "Sheet1!$D$40"]],
    "cells": [cell for i, zone in enumerate(ZONES, 1)
              for cell in ([1, i, 1, f"{zone} now"], [1, i, 2, f'=NOW("{zone}")'])]
             + [[1, 30, 1, "Units"], [1, 30, 2, "=D40"], [1, 40, 4, "1"]],
}
ZONE_OUTPUTS = {f"zone_{i}": ["k", 1, f"{zone} now"] for i, zone in enumerate(ZONES, 1)}
ZONE_SPEC = {"tools": [
    {**tool("set_units", {"units": {"type": "number"}}, {"units": ["n", "Units", 0, 0]}),
     "outputs": {"units": ["k", 1, "Units"]}},
    {**tool("read_zones", {}, {}), "outputs": ZONE_OUTPUTS},
    {**tool("read_units", {}, {}), "outputs": {"units": ["k", 1, "Units"]}},
]}
# UTC instants (ms): Vancouver's first permanent UTC-07 winter, Casablanca around Ramadan 2027 and
# after its last expanded transition, and New York past 2099 on its final rules, either side of
# the 2100 transitions.
ZONE_INSTANTS = {
    "2026-12-01T07:30Z": 1796110200000,
    "2027-01-15T12:00Z": 1800014400000,
    "2027-02-20T12:00Z": 1803124800000,
    "2088-06-15T12:00Z": 3738139200000,
    "2100-03-14T06:59Z": 4108690740000,
    "2100-03-14T07:00Z": 4108690800000,
    "2100-07-01T12:00Z": 4118126400000,
    "2100-11-07T05:59Z": 4129250340000,
    "2100-11-07T06:00Z": 4129250400000,
}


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
        try:
            self.proc.stdin.write(raw + b"\n")
            self.proc.stdin.flush()
            # A message without an answer is followed by a ping whose answer must come next.
            self.proc.stdin.write(b'{"jsonrpc":"2.0","id":"probe","method":"ping"}\n')
            self.proc.stdin.flush()
        except BrokenPipeError:
            raise AssertionError(f"stdio host exited with {self.proc.wait(timeout=10)} before {raw[:120]!r}")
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


def generate(directory, book, spec, host):
    for f, value in [("book.json", book), ("app.facade.json", spec), ("host.json", host)]:
        (directory / f).write_text(json.dumps(value))
    subprocess.run([CLI, "generate", "--book", "book.json", "--facade", "app.facade.json",
                    "--out", "bundle.json", "--budget", "1000000"], cwd=directory, check=True)
    for f in ["worker.mjs", "facade.wasm"]:
        shutil.copy(DIST / f, directory)


def stdio_journal_and_db(directory):
    import sqlite3
    stdio_journal = (directory / "journal.jsonl").read_bytes().decode().splitlines()
    (store, _), = journals(directory / "state")
    with sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True) as db:
        do_journal = [d for _, d in db.execute("SELECT seq, delta FROM journal ORDER BY seq")]
    return stdio_journal, do_journal


def raw_http(url, raw):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    try:
        with urlopen(Request(url, data=raw, headers=headers), timeout=60) as reply:
            return reply.status, reply.read()
    except HTTPError as e:
        return e.code, e.read()


INIT = request(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "parity", "version": "0"}})


def expect(seed, tx):
    return num(draw(seed, tx, (1, 1, 2), 1))


def host_text(load, edit):
    """host.json with each seed written as its exact decimal literal."""
    return ('{"audit":true,"load":{"clock_ms":1704067200000,"seed":%d},'
            '"edit":{"clock_ms":1740787200000,"seed":%d}}' % (load, edit))


def run_both(directory, text, messages):
    """One stdio process and one workerd process (fresh or restarted) answer the same messages."""
    answers = []
    # workerd embeds host.json as it starts; stdio reads it only after that.
    with server(directory, directory / "state", json.loads(text)) as base:
        (directory / "host.json").write_text(text)
        stdio = Stdio(directory)
        try:
            for raw in messages:
                over_stdio, over_http = stdio.exchange(raw.encode()), http(base + "/mcp/wide", raw.encode())
                assert over_stdio == over_http, f"{text}: {raw}\n  stdio: {over_stdio}\n  http:  {over_http}"
                answers.append(over_stdio)
        finally:
            stdio.proc.stdin.close()
            stdio.proc.wait(timeout=30)
    return answers


def sample_of(answer):
    return json.loads(answer)["result"]["structuredContent"]["sample"]


def check_journal(directory, seeds):
    stdio_journal, do_journal = stdio_journal_and_db(directory)
    assert stdio_journal == do_journal, f"journals differ:\n{stdio_journal}\n{do_journal}"
    assert [json.loads(row)["seed"] for row in do_journal] == seeds, do_journal
    for row, seed in zip(do_journal, seeds):
        assert f'"seed":{seed},' in row, row[:200]
    return len(do_journal)


def wide_seeds():
    """Full-width u64 host seeds: in the engine's 0..=i64::MAX domain they survive load, edit,
    restart and journal replay on both hosts exactly; above it both hosts refuse identically."""
    rows = 0
    read, edit = (lambda i: request(i, "tools/call", {"name": "read_sample", "arguments": {}}),
                  lambda i, units: call(i, "set_units", '{"units":%d}' % units))
    # Accepted: load, edit, restart (journal replay), edit again; every RAND equals the keyed-draw oracle.
    for seed in [2**53 + 1, 2**63 - 1]:
        edits = [seed - 7, seed ^ (1 << 40)]
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            generate(directory, RAND_BOOK, RAND_SPEC, {})
            first = run_both(directory, host_text(seed, edits[0]), [INIT, read(2), edit(3, 2), read(4)])
            second = run_both(directory, host_text(seed, edits[1]), [INIT, read(2), edit(3, 3), read(4)])
            got = [sample_of(a) for a in [first[1], first[3], second[1], second[3]]]
            want = [expect(seed, 1), expect(edits[0], 2), expect(edits[0], 2), expect(edits[1], 3)]
            assert got == want, f"seed {seed}: RAND load/edit/restart/edit {got} != {want}"
            rows += check_journal(directory, [seed] + edits)
    # Above i64::MAX at edit: both hosts refuse the batch with the same bytes, before and after a restart.
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        generate(directory, RAND_BOOK, RAND_SPEC, {})
        load = 2**53 + 1
        for wide in [2**63, 2**64 - 1]:
            answers = run_both(directory, host_text(load, wide), [INIT, edit(2, 5), read(3)])
            assert b'"isError":true' in answers[1] or b'"error"' in answers[1], answers[1]
            assert sample_of(answers[2]) == expect(load, 1)
        rows += check_journal(directory, [load])
    # Above i64::MAX at load, or above u64::MAX: both hosts refuse with the same typed JSON and journal nothing.
    for text in [host_text(2**63, 1), host_text(2**64 - 1, 1), host_text(2**64, 1)]:
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            generate(directory, RAND_BOOK, RAND_SPEC, {})
            (directory / "host.json").write_text(text)
            cli = subprocess.run([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                                  "--journal", "journal.jsonl"], cwd=directory, input=INIT.encode() + b"\n",
                                 capture_output=True, timeout=60)
            refusal = cli.stderr.decode().strip().splitlines()[-1].removeprefix("engine-facade-cli: ")
            assert cli.returncode == 1 and cli.stdout == b"", (cli.returncode, cli.stdout[:200])
            with server(directory, directory / "state", json.loads(text)) as base:
                (directory / "host.json").write_text(text)
                status, body = raw_http(base + "/mcp/wide", INIT.encode())
            assert (status, body.decode()) == (500, refusal), f"{text}: stdio {refusal!r}, http {status} {body[:300]!r}"
            assert json.loads(refusal)["code"] in ("LoadRejected", "InvalidHost"), refusal
            assert not (directory / "journal.jsonl").exists() or (directory / "journal.jsonl").read_bytes() == b""
            for _, delta_rows in journals(directory / "state"):
                assert delta_rows == [], delta_rows
    return rows


def zone_sweep():
    """NOW("<zone>") at each load instant is byte-identical over stdio and workerd."""
    import datetime
    for label, ms in ZONE_INSTANTS.items():
        assert datetime.datetime.fromtimestamp(ms / 1000, datetime.UTC).strftime("%Y-%m-%dT%H:%MZ") == label, label
    values = {}
    for label, ms in ZONE_INSTANTS.items():
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            generate(directory, ZONE_BOOK, ZONE_SPEC, {})
            text = ('{"audit":true,"load":{"clock_ms":%d,"seed":1},"edit":{"clock_ms":%d,"seed":2}}' % (ms, ms))
            answers = run_both(directory, text, [INIT, request(2, "tools/call", {"name": "read_zones", "arguments": {}})])
            out = json.loads(answers[1])["result"]["structuredContent"]
            values[label] = {zone: out[f"zone_{i}"] for i, zone in enumerate(ZONES, 1)}
    def local_minutes(label, zone):
        kind, bits = values[label][zone]
        assert kind == "number", (label, zone, values[label][zone])
        serial = struct.unpack(">d", bytes.fromhex(bits))[0]
        return round(serial * 1440)
    def offset_hours(label, zone):
        utc = ZONE_INSTANTS[label] // 60000 + 25569 * 1440
        return (local_minutes(label, zone) - utc) / 60
    assert offset_hours("2026-12-01T07:30Z", "America/Vancouver") == -7, "Vancouver keeps UTC-07 (2026e)"
    assert offset_hours("2100-03-14T06:59Z", "America/New_York") == -5
    assert offset_hours("2100-03-14T07:00Z", "America/New_York") == -4
    assert offset_hours("2100-07-01T12:00Z", "America/New_York") == -4
    assert offset_hours("2100-11-07T05:59Z", "America/New_York") == -4
    assert offset_hours("2100-11-07T06:00Z", "America/New_York") == -5
    return len(ZONE_INSTANTS) * len(ZONES)


def main():
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        generate(directory, BOOK, SPEC, HOST)
        compared = answered = 0
        with server(directory, directory / "state", HOST) as base:
            stdio = Stdio(directory)
            try:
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
        stdio_journal, do_journal = stdio_journal_and_db(directory)
        assert stdio_journal == do_journal, "journals differ"
    wide_rows = wide_seeds()
    zone_values = zone_sweep()
    print(f"parity OK: {compared} messages ({answered} answered) byte-identical over stdio and workerd; "
          f"{len(do_journal)} journal rows identical; seeds 2^53+1 and 2^63-1 exact across load, edit, restart "
          f"and replay, 2^63, 2^64-1 and 2^64 refused identically ({wide_rows} journal rows); "
          f"{zone_values} NOW(zone) values identical across {len(ZONES)} zones and {len(ZONE_INSTANTS)} instants to 2100")
    return 0


if __name__ == "__main__":
    sys.exit(main())
