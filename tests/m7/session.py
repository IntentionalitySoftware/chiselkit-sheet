"""Observe actual M6 mutations and their durable journals, not a model simulation."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

M6 = Path(__file__).resolve().parents[1] / "m6"
sys.path.insert(0, str(M6))
from client import Client, Stdio, exact, require
from host import dump, journals, server
from run import CLI, WORKER, generate, isolated
import volatile


def update(client, rid, units):
    client.next_id = 100 + rid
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
                          env={**os.environ, "M7_TRACE": "1"}) as proc:
        try:
            yield Client(Stdio(proc))
        finally:
            proc.kill()
            proc.wait(timeout=10)


@contextmanager
def do_session(directory, host, log):
    with server(directory, directory / "state", host) as url:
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--retry-regression", choices=("do", "cli"), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as name:
        regression(Path(name), args.retry_regression)


if __name__ == "__main__":
    main()
