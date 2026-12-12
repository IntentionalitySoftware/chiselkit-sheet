"""Observe actual M6 mutations and their durable journals, not a model simulation."""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Barrier

M6 = Path(__file__).resolve().parents[1] / "m6"
sys.path.insert(0, str(M6))
from client import Client, Http, Stdio, decode, exact, require
from host import dump, journals, server
from run import CLI, WORKER, expected_deltas, generate, isolated
import volatile


def update(client, rid, units, *, wire_id=None):
    client.next_id = 100 + rid if wire_id is None else wire_id
    result = client.request("tools/call", {
        "name": "book_lots",
        "arguments": {"units": units},
        "_meta": {"chiselkit.dev/requestId": rid},
    })
    require(not result.get("isError") and isinstance(result.get("structuredContent"), dict),
            f"mutation rejected: {result}")
    return result["structuredContent"]


@contextmanager
def cli_session(directory, host, log):
    dump(directory / "host.json", host)
    with subprocess.Popen([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                           "--journal", "journal.jsonl"], cwd=directory, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=log,
                          env={**os.environ, "M7_TRACE": "1" if log is not None else "0"}) as proc:
        try:
            yield Client(Stdio(proc))
        finally:
            proc.kill()
            proc.wait(timeout=10)


@contextmanager
def do_session(directory, host, log):
    with ExitStack() as stack:
        with ExitStack() as restore:
            if log is not None:
                for fd in (1, 2):
                    saved = os.dup(fd)
                    restore.callback(os.close, saved)
                    restore.callback(os.dup2, saved, fd)
                    os.dup2(log.fileno(), fd)
            url = stack.enter_context(server(directory, directory / "state",
                                             {**host, "m7_trace": log is not None}))
        yield isolated(url, "session-book")


def rows(directory, kind):
    if kind == "do":
        (_, deltas), = journals(directory / "state")
        return deltas
    return [json.loads(line) for line in (directory / "journal.jsonl").read_text().splitlines()]


def fixture(directory, kind):
    generate(directory, volatile.BOOK, volatile.spec())
    if kind == "do":
        for name in ("worker.mjs", "facade.wasm"):
            shutil.copy(WORKER / "dist" / name, directory)


def regression(directory, kind):
    fixture(directory, kind)
    start = do_session if kind == "do" else cli_session
    with start(directory, volatile.HOST, None) as client:
        client.initialize()
        first = update(client, 1, 9)
        exact(first, volatile.values(volatile.HOST["edit"], 2, 15), "first reply")
    before = rows(directory, kind)
    assert [d["tx_id"] for d in before] == [1, 2], before
    with start(directory, volatile.RESTART, None) as client:
        client.initialize()
        exact(client.success("review_lots_0", {}), first, "replayed state before retry")
        retried = update(client, 1, 9)
    after = rows(directory, kind)
    assert after == before, (f"{kind} ExactlyOnceApply: retry of logical id 1, wire id 101, "
                              f"book_lots(units=9) after restart advanced journal "
                              f"{[d['tx_id'] for d in before]} -> {[d['tx_id'] for d in after]}; "
                              f"RAND {first['sample']} -> {retried['sample']}")
    exact(retried, first, "retried reply")


NATIVE = {"LoadApply", "LoadAppend", "Apply", "JournalAppend", "Ack", "Reuse", "Restart", "Snapshot"}


def event(action, rid, tx=0):
    return {"action": action, "state": {"rid": rid, "tx": tx}}


def extract(log, marks):
    """Merge driver observations by byte position in a process-private, append-only log."""
    events = []
    start = 0
    raw = log.read_bytes()
    for end, marker in [*marks, (len(raw), None)]:
        segment = raw[start:end]
        require(not segment or segment.endswith(b"\n"), "partial product line at a driver boundary")
        for line in segment.splitlines():
            if not line.startswith(b"M7 "):
                continue
            native = decode(line[3:])
            require(isinstance(native, dict) and native.keys() == {"action", "state"}
                    and native["action"] in NATIVE, f"not a product observation: {native}")
            state = native["state"]
            require(isinstance(state, dict) and state.keys() == {"rid", "tx"}
                    and type(state["rid"]) is int and type(state["tx"]) is int,
                    f"incomplete product observation: {native}")
            events.append(native)
        if marker is not None:
            events.append(marker)
        start = end
    require(any(e["action"] in NATIVE for e in events),
            "missing product M7 logging: no prefixed observations from candidate process")
    return events


def check_observations(events, before, after, replies):
    load, first = expected_deltas([{"edits": volatile.BOOK["cells"]},
                                   {"edits": [[1, 9, 5, "9"]]}], volatile.HOST)

    def check_delta(actual, expected):
        # Candidate may also persist idempotency metadata in the input journal.
        exact({k: actual[k] for k in expected}, expected, "observed journal row")

    require(len(before) == 3 and before == after[:3], "initial journal changed across replay")
    check_delta(before[0], load)
    check_delta(before[1], first)
    actions = [(e["action"], e["state"]["rid"], e["state"]["tx"]) for e in events]
    require([a for a in actions if a[0] == "LoadAppend"] == [("LoadAppend", 0, 1)],
            "exactly one initial append must be logged")
    require([a for a in actions if a[0] == "Restart"] == [("Restart", 0, len(before))],
            "Restart must report the actual recovered journal head")
    appended = [(rid, tx) for a, rid, tx in actions if a == "JournalAppend"]
    require([tx for _, tx in appended] == [d["tx_id"] for d in after[1:]],
            f"logged appends {appended} disagree with physical journal")
    by_tx = {1: (0, volatile.HOST["load"], 10)}
    for (rid, tx), row in zip(appended, after[1:], strict=True):
        require(rid in (1, 3), f"unsent logical id {rid}")
        units = 9 if rid == 1 else 8
        host = volatile.HOST["edit"] if tx <= len(before) else volatile.RESTART["edit"]
        check_delta(row, {**first, **host, "tx_id": tx,
                          "ops": [{**first["ops"][0], "input": str(units)}]})
        by_tx[tx] = (rid, host, 6 + units)
    acks = [(rid, tx) for a, rid, tx in actions if a == "Ack"]
    require(len(replies) == len(acks), f"observed {len(replies)} replies but logged {acks}")
    for (rid, tx), (sent, reply) in zip(acks, replies, strict=True):
        require(tx in by_tx and by_tx[tx][0] == rid == sent, f"Ack {rid}/{tx} for call {sent}")
        _, host, exposure = by_tx[tx]
        exact(reply, volatile.values(host, tx, exposure), f"Ack {rid}/{tx} vs MCP reply")


def check_digest(directory, host, tx, units):
    (file, _), = journals(directory / "state")
    with sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True) as db:
        (digest,), = db.execute("SELECT digest FROM state_commitment").fetchall()
    exact(digest, volatile.digest(host, tx, units), "DO full-state commitment")


def capture(directory, kind):
    fixture(directory, kind)
    start = do_session if kind == "do" else cli_session
    path = directory / "product.log"
    marks, replies = [], []
    with path.open("xb", buffering=0) as log:
        def observe(action, rid=0):
            marks.append((os.fstat(log.fileno()).st_size, event(action, rid)))

        def send(client, rid, units):
            observe("Send", rid)
            reply = update(client, rid, units)
            replies.append((rid, reply))
            return reply

        with start(directory, volatile.HOST, log) as client:
            client.initialize()
            exact(client.success("review_lots_0", {}), volatile.values(volatile.HOST["load"], 1, 10),
                  "load result")
            send(client, 1, 9)
            # The transport shim received this reply, but the logical caller did not.
            observe("Timeout", 1)
            intervening = send(client, 3, 8)
        observe("Crash")
        before = rows(directory, kind)
        if kind == "do":
            check_digest(directory, volatile.HOST["edit"], 3, 8)
        with start(directory, volatile.RESTART, log) as client:
            client.initialize()
            exact(client.success("review_lots_0", {}), intervening, "replayed result before retry")
            if kind == "do":
                check_digest(directory, volatile.HOST["edit"], 3, 8)
            send(client, 1, 9)
            final = client.success("review_lots_0", {})
    after = rows(directory, kind)
    head = after[-1]
    host = volatile.HOST["edit"] if len(after) == len(before) else volatile.RESTART["edit"]
    units = int(head["ops"][0]["input"])
    exact(final, volatile.values(host, head["tx_id"], 6 + units), "final read vs durable head")
    if kind == "do":
        check_digest(directory, host, len(after), units)
    events = extract(path, marks)
    check_observations(events, before, after, replies)
    return events


def contention(directory, shared):
    fixture(directory, "do")
    calls = [(1, 9), (1, 9) if shared else (3, 8)]
    with do_session(directory, volatile.HOST, None) as first:
        clients = [first, Client(Http(first.transport.url))]
        for client in clients:
            client.initialize()
        barrier = Barrier(2, timeout=30)

        def send(i):
            barrier.wait()
            return update(clients[i], *calls[i], wire_id=201 + i)

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(send, range(2)))
        live = first.success("review_lots_0", {})
    journal = rows(directory, "do")
    expected = {units for _, units in calls}
    require(len(journal) == len(expected) + 1,
            f"concurrent calls {calls}: {len(journal) - 1} durable updates, expected {len(expected)}")
    load, = expected_deltas([{"edits": volatile.BOOK["cells"]}], volatile.HOST)
    exact({k: journal[0][k] for k in load}, load, "contention initial load")
    observed = {}
    for tx, row in enumerate(journal[1:], 2):
        op, = row["ops"]
        units = int(op["input"])
        require(units in expected and units not in observed, "unexpected/missing concurrent write")
        shape = {**volatile.HOST["edit"], "tx_id": tx,
                 "ops": [{"op": "set", "sheet_id": 1, "row": 9, "col": 5, "input": str(units)}]}
        exact({k: row[k] for k in shape}, shape, "contention update")
        observed[units] = volatile.values(volatile.HOST["edit"], tx, 6 + units)
    for reply, (_, units) in zip(replies, calls, strict=True):
        exact(reply, observed[units], "concurrent client reply vs physical append")
    last = int(journal[-1]["ops"][0]["input"])
    exact(live, observed[last], "final concurrent read")
    check_digest(directory, volatile.HOST["edit"], len(journal), last)
    print(f"DO concurrent {calls}: journal tx {[d['tx_id'] for d in journal]}; both replies checked")


def run_contention():
    for shared in (False, True):
        with tempfile.TemporaryDirectory() as name:
            contention(Path(name), shared)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--retry-regression", choices=("do", "cli"))
    group.add_argument("--contention", action="store_true", help="isolated two-client DO races")
    group.add_argument("output", nargs="?", type=Path, help="directory for new conform traces")
    parser.add_argument("--kind", choices=("do", "cli"), help="capture just one candidate")
    args = parser.parse_args()
    if args.kind and not args.output:
        parser.error("--kind is only used when capturing traces")
    if args.retry_regression:
        with tempfile.TemporaryDirectory() as name:
            regression(Path(name), args.retry_regression)
        return
    if args.contention:
        run_contention()
        return
    args.output.mkdir(parents=True, exist_ok=True)
    errors, captures = [], {}
    for kind in (args.kind,) if args.kind else ("do", "cli"):
        destination = args.output / f"{kind}.jsonl"
        require(not destination.exists(), f"refusing stale trace output: {destination}")
        with tempfile.TemporaryDirectory() as name:
            try:
                captures[kind] = capture(Path(name), kind)
            except (AssertionError, ValueError) as exc:
                errors.append(f"{kind}: {exc}")
    if errors:
        sys.exit("\n".join(errors))
    for kind, events in captures.items():
        with (args.output / f"{kind}.jsonl").open("x") as out:
            for observation in events:
                print(json.dumps(observation, separators=(",", ":")), file=out)
        print(f"{kind}: {len(events)} observations; physical journal, replies and restart checked")


if __name__ == "__main__":
    main()
