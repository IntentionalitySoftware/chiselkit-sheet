"""Adversarial M7 probes against the real DO (workerd) and stdio CLI hosts."""

import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier
from urllib.request import Request, urlopen
from urllib.error import HTTPError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[0] / "m6"))
sys.path.insert(0, str(HERE))
from client import decode, encode, require
from host import dump, journals, server
from session import fixture, rows as cli_rows
import volatile
from run import CLI

KEY = "chiselkit.dev/requestId"
INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "m7-adv", "version": "1"}}}


def call_msg(wire, units, meta=..., name="book_lots"):
    params = {"name": name, "arguments": {"units": units} if units is not None else {}}
    if meta is not ...:
        params["_meta"] = meta
    return {"jsonrpc": "2.0", "id": wire, "method": "tools/call", "params": params}


def keyed(wire, rid, units):
    return call_msg(wire, units, {KEY: rid})


def raw_result(text):
    """The exact bytes of the 'result' member, plus the decoded envelope."""
    obj = decode(text)
    if "result" not in obj:
        return None, obj
    i = text.index(b'"result":') + len(b'"result":')
    return text[i:text.rindex(b"}")], obj


class HttpRaw:
    def __init__(self, base, book):
        self.url = f"{base}/mcp/{book}"

    def send(self, message):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if message.get("method") != "initialize":
            headers["MCP-Protocol-Version"] = "2025-06-18"
        try:
            with urlopen(Request(self.url, data=encode(message), headers=headers), timeout=60) as r:
                return r.read()
        except HTTPError as e:
            return b"HTTP %d %s" % (e.code, e.read())


class StdioRaw:
    def __init__(self, proc):
        self.proc = proc
        self.buf = b""

    def send(self, message):
        self.proc.stdin.write(encode(message) + b"\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            require(line, "stdio EOF")
            obj = decode(line.rstrip(b"\n"))
            if "id" in obj:
                return line.rstrip(b"\n")


@contextmanager
def do_host(d, host, log=None):
    if log is not None:
        saved = [os.dup(1), os.dup(2)]
        os.dup2(log.fileno(), 1); os.dup2(log.fileno(), 2)
    try:
        cm = server(d, d / "state", {**host, "m7_trace": log is not None})
        base = cm.__enter__()
    finally:
        if log is not None:
            os.dup2(saved[0], 1); os.dup2(saved[1], 2)
            os.close(saved[0]); os.close(saved[1])
    try:
        yield lambda book="adv": HttpRaw(base, book)
    finally:
        cm.__exit__(None, None, None)


@contextmanager
def cli_host(d, host, log=None, journal="journal.jsonl"):
    dump(d / "host.json", host)
    args = [CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json"]
    if journal:
        args += ["--journal", journal]
    proc = subprocess.Popen(args, cwd=d, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=log if log is not None else subprocess.DEVNULL,
                            env={**os.environ, "M7_TRACE": "1" if log is not None else "0"})
    try:
        c = StdioRaw(proc)
        yield lambda book=None: c
    finally:
        proc.kill(); proc.wait(timeout=10)


def start(kind):
    return do_host if kind == "do" else cli_host


def journal(d, kind, which=None):
    if kind == "cli":
        return cli_rows(d, kind)
    js = journals(d / "state")
    if which is None:
        require(len(js) == 1, f"expected 1 workbook, got {len(js)}")
        return js[0][1]
    return js


def receipts(d, kind):
    if kind == "cli":
        return {r["receipt"]["request_id"]: r["tx_id"] for r in cli_rows(d, kind) if r.get("receipt")}
    (f, _), = journals(d / "state")
    with sqlite3.connect(f"{f.as_uri()}?mode=ro", uri=True) as db:
        return dict(db.execute("SELECT request_id, tx FROM receipts"))


def init(c):
    c.send(INIT)
    return c


def result_of(reply):
    raw, obj = raw_result(reply)
    require(raw is not None, f"expected result, got {reply[:300]!r}")
    return raw, obj


# ---------------------------------------------------------------- probes

def p_same_key_different_args(d, kind):
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        a, _ = result_of(c.send(keyed(1, 1, 9)))
        n = len(journal(d, kind))
        b, _ = result_of(c.send(keyed(2, 1, 5)))
        require(a == b, f"same key, different args: result bytes differ {a!r} vs {b!r}")
        require(len(journal(d, kind)) == n, "same key, different args appended a delta")
        units = journal(d, kind)[-1]["ops"][0]["input"]
        require(units == "9", f"journal holds units={units}, not the first operation")


def p_concurrent_same_key_different_args(d, kind):
    if kind != "do":
        return "stdio is one serial pipe; covered by sequential probe"
    with start(kind)(d, volatile.HOST) as c:
        init(c())
        n = len(journal(d, kind))
        k = 12
        gate = Barrier(k)

        def go(i):
            cl = c()
            gate.wait()
            return cl.send(keyed(10 + i, 2, 1 + i))
        with ThreadPoolExecutor(k) as ex:
            replies = list(ex.map(go, range(k)))
        raws = {result_of(r)[0] for r in replies}
        rows = journal(d, kind)
        require(len(rows) == n + 1, f"{k} concurrent copies of key 2 appended {len(rows) - n} deltas")
        require(len(raws) == 1, f"concurrent copies returned {len(raws)} different results")
        rec = receipts(d, kind)
        require(rec.get(2) == rows[-1]["tx_id"], f"receipt {rec} vs head {rows[-1]['tx_id']}")


def p_request_id_domain(d, kind):
    bad = [0, -1, 2**53, 2**64, 2**64 + 1, 10**30, 1.5, 1.0, 1e0, "1", None, True, [1], {"a": 1}]
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        n = len(journal(d, kind))
        for i, rid in enumerate(bad):
            reply = c.send(keyed(100 + i, rid, 7))
            obj = decode(reply) if not reply.startswith(b"HTTP") else {"error": reply}
            require("error" in obj or obj.get("result", {}).get("isError"),
                    f"request_id {rid!r} accepted: {reply[:200]!r}")
        require(len(journal(d, kind)) == n, f"invalid request_ids consumed txs: {len(journal(d, kind)) - n}")
        top = 2**53 - 1
        a, _ = result_of(c.send(keyed(200, top, 7)))
        b, _ = result_of(c.send(keyed(201, top, 3)))
        require(a == b and len(journal(d, kind)) == n + 1, "max safe request_id not deduplicated")
        near, _ = result_of(c.send(keyed(202, top - 1, 4)))
        require(near != a and len(journal(d, kind)) == n + 2, "2^53-2 collided with 2^53-1")
        rec = receipts(d, kind)
        require(set(rec) >= {top, top - 1}, f"receipt ids not exact: {sorted(rec)}")
    with start(kind)(d, volatile.RESTART) as c:
        c = init(c())
        b2, _ = result_of(c.send(keyed(300, top, 1)))
        require(b2 == a and len(journal(d, kind)) == n + 2, "max safe id lost across restart")


def p_missing_request_id(d, kind):
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        n = len(journal(d, kind))
        for meta in (..., {}, {"other": 1}, {KEY + "x": 1}):
            c.send(call_msg(1, 9, meta))
            c.send(call_msg(1, 9, meta))
        require(len(journal(d, kind)) == n + 8, f"unkeyed calls: {len(journal(d, kind)) - n} txs, expected 8")
        require(receipts(d, kind) == {}, "unkeyed calls left receipts")
        # read-only tool with a key: not a mutation, must not burn the key
        c.send(call_msg(2, None, {KEY: 4}, name="review_lots_0"))
        # failed validation with a key: must not burn the key either
        c.send(call_msg(3, "x", {KEY: 4}))
        m = len(journal(d, kind))
        require(m == n + 8, "read/failed keyed call consumed a tx")
        a, _ = result_of(c.send(keyed(4, 4, 6)))
        require(len(journal(d, kind)) == m + 1, "key 4 not applied after read/failed attempts")
        require(b'"isError":true' not in a, f"key 4 replay is an error: {a!r}")


def p_cross_workbook(d, kind):
    if kind != "do":
        with start(kind)(d, volatile.HOST, journal="a.jsonl") as c:
            a, _ = result_of(init(c()).send(keyed(1, 1, 9)))
        with start(kind)(d, volatile.HOST, journal="b.jsonl") as c:
            b, _ = result_of(init(c()).send(keyed(1, 1, 5)))
        ra = [json.loads(l) for l in (d / "a.jsonl").read_text().splitlines()]
        rb = [json.loads(l) for l in (d / "b.jsonl").read_text().splitlines()]
        require(len(ra) == 2 and len(rb) == 2 and rb[1]["ops"][0]["input"] == "5",
                "same request_id in a second journal did not apply independently")
        return
    with start(kind)(d, volatile.HOST) as c:
        a, _ = result_of(init(c("bookA")).send(keyed(1, 1, 9)))
        b, _ = result_of(init(c("bookB")).send(keyed(1, 1, 5)))
        c2, _ = result_of(init(c("bookA")).send(keyed(2, 1, 5)))
        require(a != b and c2 == a, "request_id keyspace leaked between workbooks")
        js = journal(d, kind, which=True)
        require(sorted(len(r) for _, r in js) == [2, 2], f"journal lengths {[len(r) for _, r in js]}")
        inputs = sorted(r[1]["ops"][0]["input"] for _, r in js)
        require(inputs == ["5", "9"], f"workbook inputs {inputs}")


def p_out_of_order_and_retention(d, kind, n=60):
    orig = {}
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        for rid in range(1, n + 1):
            orig[rid] = result_of(c.send(keyed(rid, rid, rid % 7 + 1)))[0]
        for i, rid in enumerate(random.Random(7).sample(range(1, n + 1), n)):
            got = result_of(c.send(keyed(1000 + i, rid, 1)))[0]
            require(got == orig[rid], f"out-of-order retry of {rid}: result changed")
    head = len(journal(d, kind))
    require(head == n + 1, f"journal {head}, expected {n + 1}")
    for host in (volatile.RESTART, volatile.HOST):
        with start(kind)(d, host) as c:
            c = init(c())
            for rid in (1, n, n // 2):
                got = result_of(c.send(keyed(5000 + rid, rid, 2)))[0]
                require(got == orig[rid], f"retention: key {rid} result changed after restart")
    require(len(journal(d, kind)) == head, "retries after restart appended")


def p_eviction_storm(d, kind, rounds=25):
    rng = random.Random(1234)
    acked = {}
    nxt = 1
    for r in range(rounds):
        host = volatile.HOST if r % 2 == 0 else volatile.RESTART
        with start(kind)(d, host) as c:
            c = init(c())
            for _ in range(rng.randint(0, 3)):
                if acked and rng.random() < 0.5:
                    rid = rng.choice(list(acked))
                    got = result_of(c.send(keyed(rid, rid, 1)))[0]
                    require(got == acked[rid], f"round {r}: retry of {rid} changed")
                else:
                    acked[nxt] = result_of(c.send(keyed(nxt, nxt, nxt % 5 + 1)))[0]
                    nxt += 1
        rows = journal(d, kind) if (kind == "cli" or journals(d / "state")) else []
        require(len(rows) == (len(acked) + 1 if rows else 0), f"round {r}: journal {len(rows)} vs {len(acked)}+1")
    rec = receipts(d, kind)
    require(sorted(rec) == sorted(acked), "receipts != acked keys")


def p_random_kill(d, kind, rounds=40):
    """Kill the host at a random instant while a keyed write/retry is in flight; keys never repeat."""
    rng = random.Random(99 if kind == "do" else 98)
    acked = {}
    for r in range(rounds):
        rid = rng.randint(1, 12)
        host = volatile.HOST if r % 2 == 0 else volatile.RESTART
        if kind == "cli":
            dump(d / "host.json", host)
            proc = subprocess.Popen([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                                     "--journal", "journal.jsonl"], cwd=d, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            proc.stdin.write(encode(INIT) + b"\n" + encode(keyed(1, rid, r % 9 + 1)) + b"\n")
            proc.stdin.flush()
            time.sleep(rng.random() * 0.02)
            proc.send_signal(signal.SIGKILL); proc.wait()
            out = proc.stdout.read().splitlines()
        else:
            with do_host(d, host) as c:
                cl = c()
                with ThreadPoolExecutor(2) as ex:
                    fut = ex.submit(lambda: cl.send(keyed(1, rid, r % 9 + 1)))
                    time.sleep(rng.random() * 0.05)
                    # leaving the context terminates workerd
                    out_holder = fut
                out = []
        rows = journal(d, kind) if (kind == "cli" or journals(d / "state")) else []
        keys = [k for k in receipts(d, kind)] if rows else []
        require(len(keys) == len(set(keys)), f"round {r}: duplicate receipts {keys}")
        require(len(rows) == len(keys) + (1 if rows else 0),
                f"round {r}: {len(rows)} rows for {len(keys)} receipts (unkeyed or duplicate append)")
    # now every committed key must return its committed tx without a new append
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        before = journal(d, kind)
        rec = receipts(d, kind)
        for rid in rec:
            c.send(keyed(900 + rid, rid, 1))
        require(journal(d, kind) == before, "retry after random kills appended")


def p_stdio_pipelined_dupes(d, kind):
    if kind != "cli":
        return "stdio only"
    dump(d / "host.json", volatile.HOST)
    proc = subprocess.Popen([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                             "--journal", "journal.jsonl"], cwd=d, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        burst = [encode(INIT)] + [encode(keyed(10 + i, 2, 1 + i % 9)) for i in range(40)]
        burst += [encode(call_msg(100 + i, 3)) for i in range(5)]
        proc.stdin.write(b"\n".join(burst) + b"\n"); proc.stdin.flush()
        replies = {}
        while len(replies) < 46:
            line = proc.stdout.readline()
            require(line, "stdio EOF")
            obj = decode(line.rstrip(b"\n"))
            if "id" in obj:
                replies[obj["id"]] = line.rstrip(b"\n")
    finally:
        proc.kill(); proc.wait()
    raws = {result_of(replies[10 + i])[0] for i in range(40)}
    require(len(raws) == 1, f"pipelined copies of key 2 returned {len(raws)} results")
    rows = cli_rows(d, kind)
    require(len(rows) == 1 + 1 + 5, f"pipelined: {len(rows)} rows, expected 7")


def p_notification_and_dup_members(d, kind):
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        n = len(journal(d, kind))
        note = {"jsonrpc": "2.0", "method": "tools/call",
                "params": {"name": "book_lots", "arguments": {"units": 3}, "_meta": {KEY: 7}}}
        if kind == "cli":
            c.proc.stdin.write(encode(note) + b"\n"); c.proc.stdin.flush()
        else:
            c.send(note)
        c.send({"jsonrpc": "2.0", "id": 5, "method": "ping"})
        require(len(journal(d, kind)) == n, "tools/call notification applied a write")
        raw = (b'{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"book_lots",'
               b'"arguments":{"units":4},"_meta":{"' + KEY.encode() + b'":8,"' + KEY.encode() + b'":9}}}')
        if kind == "cli":
            c.proc.stdin.write(raw + b"\n"); c.proc.stdin.flush()
            line = c.proc.stdout.readline()
        else:
            req = Request(c.url, data=raw, headers={"Accept": "application/json, text/event-stream",
                                                    "Content-Type": "application/json",
                                                    "MCP-Protocol-Version": "2025-06-18"})
            try:
                line = urlopen(req, timeout=30).read()
            except HTTPError as e:
                line = e.read()
        rec = receipts(d, kind)
        return f"dup-member requestId -> {line[:120]!r}; receipts={rec}; rows {len(journal(d, kind)) - n}"


def p_torn_tail_every_offset(d, kind):
    if kind != "cli":
        return "stdio journal only"
    with start(kind)(d, volatile.HOST) as c:
        c = init(c())
        one = result_of(c.send(keyed(1, 1, 9)))[0]
        result_of(c.send(keyed(2, 3, 8)))
    full = (d / "journal.jsonl").read_bytes()
    lines = full.splitlines(keepends=True)
    prefix = b"".join(lines[:-1])
    last = lines[-1]
    for cut in range(0, len(last)):
        (d / "journal.jsonl").write_bytes(prefix + last[:cut])
        with start(kind)(d, volatile.RESTART) as c:
            c = init(c())
            r1 = result_of(c.send(keyed(3, 1, 2)))[0]
            require(r1 == one, f"cut {cut}: key 1 changed")
            r3 = c.send(keyed(4, 3, 8))
            result_of(r3)
        rows = cli_rows(d, kind)
        require(len(rows) == 3 and rows[2].get("receipt", {}).get("request_id") == 3,
                f"cut {cut}: journal {[(r['tx_id'], (r.get('receipt') or {}).get('request_id')) for r in rows]}")
    return f"{len(last)} cut points"


PROBES = [p_stdio_pipelined_dupes, p_notification_and_dup_members, p_torn_tail_every_offset, p_same_key_different_args, p_concurrent_same_key_different_args, p_request_id_domain,
          p_missing_request_id, p_cross_workbook, p_out_of_order_and_retention,
          p_eviction_storm, p_random_kill]


def main():
    kinds = sys.argv[1].split(",") if len(sys.argv) > 1 else ["cli", "do"]
    only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None
    failed = 0
    for kind in kinds:
        for probe in PROBES:
            if only and probe.__name__ not in only:
                continue
            with tempfile.TemporaryDirectory() as name:
                d = Path(name)
                fixture(d, kind)
                t = time.monotonic()
                try:
                    note = probe(d, kind)
                    print(f"PASS {kind} {probe.__name__} {time.monotonic() - t:.1f}s {note or ''}", flush=True)
                except Exception as exc:
                    failed += 1
                    print(f"FAIL {kind} {probe.__name__}: {type(exc).__name__}: {exc}", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
