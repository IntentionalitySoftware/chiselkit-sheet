"""M9: a WASM trap in one hosted workbook recycles the instance without losing
any other workbook (CHIS-83: one trap kills the shared instance).

The production Worker (facade/worker, built unmodified) runs in workerd behind
tests/m9/trap-entry.mjs, which counts instances and injects one real trap in
the real instance on request. Two workbooks share the isolate. Required:

* the trapped request is not acknowledged and appends no journal row;
* the other workbook answers its committed state on its next request;
* the trapped workbook answers its committed state and accepts new writes;
* exactly one new instance per trap, and no call ever reaches a trapped instance;
* a formula that trapped before M9 (DAY of a huge negative serial) answers #NUM!.
"""

import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests/m6"))
from client import VERSION, Client, Http, RpcError  # noqa: E402
from host import dump, journals  # noqa: E402
from run import CLI, WORKER, generate  # noqa: E402
from scenario import tool  # noqa: E402
import volatile  # noqa: E402

NUM = ["error", "#NUM!"]
OUTPUTS = {"double": ["k", 1, "Double"], "day": ["k", 1, "Day"]}
BOOK = {"sheets": [[1, "Sheet1"]], "names": [["Units", "Sheet1!$D$4"]],
        "cells": [[1, 1, 1, "Double"], [1, 1, 2, "=D4*2"],
                  [1, 2, 1, "Day"], [1, 2, 2, "=DAY(D4)"], [1, 4, 4, "44927"]]}
SPEC = {"tools": [tool("set_units", {"units": {"type": "number"}}, {"units": ["n", "Units", 0, 0]}, OUTPUTS),
                  tool("read_units", {}, {}, OUTPUTS), tool("quote_units", {}, {}, OUTPUTS)]}


def day(serial):
    import datetime
    return number((datetime.date(1899, 12, 30) + datetime.timedelta(days=serial)).day)


def number(x):
    import struct
    return ["number", struct.pack(">d", float(x)).hex()]


@contextmanager
def server(directory, state):
    binary = shutil.which("workerd") or ROOT / "target/m6-tools/node_modules/.bin/workerd"
    state.mkdir(exist_ok=True)
    read, write = os.pipe()
    try:
        proc = subprocess.Popen([binary, "serve", "config.capnp", "-d", f"state={state}",
                                 "--control-fd", str(write)], pass_fds=(write,), cwd=directory)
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


def stats(url):
    with urlopen(f"{url}/__m9/stats", timeout=30) as reply:
        return json.load(reply)


def trapped_call(url, book, name, arguments):
    """One tools/call carrying the trap header; returns how it failed (or that it did not)."""
    message = {"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    request = Request(f"{url}/mcp/{book}", data=json.dumps(message).encode(), headers={
        "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
        "MCP-Protocol-Version": VERSION, "x-m9-trap": "1"})
    try:
        with urlopen(request, timeout=60) as reply:
            body = json.loads(reply.read())
            if "error" in body or body.get("result", {}).get("isError"):
                return "refused"
            return f"acknowledged: {json.dumps(body)[:200]}"
    except HTTPError as error:
        return f"HTTP {error.code}"


def attempt(failures, label, action):
    try:
        return action()
    except (RpcError, HTTPError, OSError, ValueError, AssertionError) as error:
        failures.append(f"{label}: {type(error).__name__}: {str(error)[:200]}")
        return None


def expect(failures, label, got, want):
    if got != want:
        failures.append(f"{label}: got {got}, expected {want}")


def exercise(url, state):
    failures = []
    a, b = Client(Http(f"{url}/mcp/A")), Client(Http(f"{url}/mcp/B"))
    a.initialize()
    b.initialize()
    expect(failures, "A set_units(45000)", a.success("set_units", {"units": 45000}), {"double": number(90000), "day": day(45000)})
    expect(failures, "B set_units(45100)", b.success("set_units", {"units": 45100}), {"double": number(90200), "day": day(45100)})
    before = stats(url)
    rows_before = sorted(len(rows) for _, rows in journals(state))
    outcome = trapped_call(url, "A", "set_units", {"units": 45200})
    if outcome.startswith("acknowledged"):
        failures.append(f"trapped write was {outcome}")
    after_trap = stats(url)
    expect(failures, "injected traps", (after_trap["injected"], after_trap["traps"] - before["traps"]), (1, 1))
    expect(failures, "journal rows after the trapped write", sorted(len(rows) for _, rows in journals(state)),
           rows_before)
    expect(failures, "B after A's trap", attempt(failures, "B read_units after the trap",
                                                 lambda: b.success("read_units", {})),
           {"double": number(90200), "day": day(45100)})
    expect(failures, "A after its own trap", attempt(failures, "A read_units after the trap",
                                                     lambda: a.success("read_units", {})),
           {"double": number(90000), "day": day(45000)})
    expect(failures, "A set_units(45300) after the trap", attempt(failures, "A set_units after the trap",
                                                              lambda: a.success("set_units", {"units": 45300})),
           {"double": number(90600), "day": day(45300)})
    after = stats(url)
    expect(failures, "new instances per trap", after["instances"] - before["instances"], 1)
    expect(failures, "calls into a trapped instance", after["poisoned_calls"], 0)
    expect(failures, "journal rows (A: load + 2 edits, B: load + 1 edit)",
           sorted(len(rows) for _, rows in journals(state)), [2, 3])
    expect(failures, "A set_units(-1E16): DAY of a huge negative serial", attempt(
        failures, "A set_units(-1E16)", lambda: a.success("set_units", {"units": -1e16})),
        {"double": number(-2e16), "day": NUM})
    expect(failures, "B after A's huge serial", attempt(failures, "B read_units after the huge serial",
                                                        lambda: b.success("read_units", {})),
           {"double": number(90200), "day": day(45100)})
    expect(failures, "calls into a trapped instance (end)", stats(url)["poisoned_calls"], 0)
    return failures


def main():
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        print("==> M9 Worker: build the production Worker unmodified")
        subprocess.run(["cargo", "build", "--release", "-p", "engine-facade-cli"], check=True, cwd=ROOT)
        generate(directory, BOOK, SPEC)
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], check=True, cwd=WORKER)
        subprocess.run(["npm", "run", "build"], check=True, cwd=WORKER)
        for f in ("worker.mjs", "facade.wasm"):
            shutil.copy(WORKER / "dist" / f, directory)
        for f in ("trap-entry.mjs", "config.capnp"):
            shutil.copy(HERE / f, directory)
        dump(directory / "host.json", volatile.HOST)
        state = directory / "state"
        with server(directory, state) as url:
            failures = exercise(url, state)
    for failure in failures:
        print(f"M9 FAIL worker trap: {failure}")
    print(f"M9 Worker trap recycling: {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
