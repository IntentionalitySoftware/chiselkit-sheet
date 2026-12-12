"""Freeze referee answers first. Both candidates receive only a generated bundle and host inputs."""

import argparse
import copy
import json
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from client import Client, Http, RpcError, Stdio, exercise, observe_replay, read_state
from host import HERE, ROOT, commitments, dump, journal_only, journals, server
from scenario import prepare, tool
import volatile


CLI = ROOT / "target/release/engine-facade-cli"
WORKER = ROOT / "facade/worker"


def generate(directory, book, spec, *, reject=None, budget=1_000_000):
    book_path, spec_path, artifact = (directory / f for f in ("book.json", "app.facade.json", "bundle.json"))
    dump(book_path, book)
    dump(spec_path, spec)
    artifact.unlink(missing_ok=True)
    command = [CLI, "generate", "--book", book_path, "--facade", spec_path, "--out", artifact,
               "--budget", str(budget)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if reject:
        assert result.returncode and not artifact.exists(), f"{reject}: invalid handler emitted"
        error = json.loads(result.stderr.strip().splitlines()[-1])
        assert error.get("code") == reject, (error, reject)
    else:
        assert not result.returncode, result.stderr
        json.loads(artifact.read_text())
    spec_path.unlink()
    book_path.unlink()


def generation_checks(directory, dcf):
    for n in [2, 9]:
        generate(directory, volatile.BOOK, volatile.spec(n), reject="InvalidFacade")
    generate(directory, volatile.BOOK, volatile.spec(), budget=1, reject="BudgetExceeded")
    update = next(t for t in dcf["spec"]["tools"] if t["writes"])
    name, arg = update["name"], next(iter(update["writes"]))
    for binding, code in [
        (["t", 3, "Sales", 0], "UndeclaredExtent"),
        (list(next(iter(update["outputs"].values()))), "UndeclaredExtent"),
        (["n", "TaxRate", 1, 0], "UndeclaredExtent"),
    ]:
        bad = copy.deepcopy(dcf["spec"])
        next(t for t in bad["tools"] if t["name"] == name)["writes"][arg] = binding
        generate(directory, dcf["book"], bad, reject=code)
    declared = {**dcf["book"], "names": [*dcf["book"]["names"], ["ProjectSales", "Projects!$B$4:$B$1003"]]}
    good = copy.deepcopy(dcf["spec"])
    next(t for t in good["tools"] if t["name"] == name)["writes"][arg] = ["n", "ProjectSales", 0, 0]
    generate(directory, declared, good)
    for name in ["trace_cell", "set_cell"]:
        bad = volatile.spec()
        bad["tools"][0]["name"] = name
        generate(directory, volatile.BOOK, bad, reject="InvalidFacade")


@contextmanager
def stdio(directory, host=volatile.HOST):
    dump(directory / "host.json", host)
    with subprocess.Popen([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json"],
                          cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            yield Client(Stdio(proc))
        finally:
            proc.terminate()


def expected_deltas(stages, host):
    return [{"tx_id": i, **host["load" if i == 1 else "edit"],
             "ops": [{"op": "set", "sheet_id": s, "row": r, "col": c, "input": raw}
                     for s, r, c, raw in stage["edits"]]}
            for i, stage in enumerate(stages, 1)]


def check_journals(state, expected):
    def canonical(rows):
        # Fields of a single domain update target distinct cells and may be applied in either order.
        return json.dumps([{**row, "ops": row["ops"] if i == 0 else
                            sorted(row["ops"], key=lambda op: (op["sheet_id"], op["row"], op["col"]))}
                           for i, row in enumerate(rows)], sort_keys=True)
    actual = [canonical(rows) for _, rows in journals(state)]
    assert sorted(actual) == sorted(map(canonical, expected)), "DO input journal != independent edit histories"


def isolated(base, path):
    return Client(Http(f"{base}/mcp/{path}"))


def no_alternate_route(base):
    for path in ["/admin/A/stats", "/admin/A/evict", "/apply_batch", "/mcp/A/set_cell"]:
        req = Request(base + path, data=b"{}", headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=5) as response:
                raise AssertionError(f"unexpected HTTP route: {path} {response.status}")
        except HTTPError as e:
            assert e.code in (404, 405), (path, e.code)


def business(directory, case):
    generate(directory, case["book"], case["spec"])
    with stdio(directory) as client:
        native = exercise(client, case)
    disk = directory / (case["id"] + "-disk")
    fresh = directory / (case["id"] + "-replay")
    with server(directory, disk, volatile.HOST) as url:
        assert exercise(isolated(url, "A"), case) == native
        b = isolated(url, "B")
        b.initialize()
        read_state(b, case, case["stages"][0])
        no_alternate_route(url)
    history = expected_deltas(case["stages"], volatile.HOST)
    check_journals(disk, [history, history[:1]])
    live = commitments(disk)
    journal_only(disk, fresh)
    with server(directory, fresh, volatile.RESTART) as url:
        assert observe_replay(isolated(url, "A"), case) == native
        b = isolated(url, "B")
        b.initialize()
        read_state(b, case, case["stages"][0])
    check_journals(fresh, [history, history[:1]])
    assert live == commitments(fresh), "cold replay changed full-workbook commitment"
    print(case["id"], "stdio = workerd = journal-only restart; second workbook isolated")


def signed_zero(directory):
    book = {"sheets": [[1, "Sheet1"]], "names": [["Units", "Sheet1!$D$4"]],
            "cells": [[1, 1, 1, "Quantity"], [1, 1, 2, "=D4"], [1, 4, 4, "1"]]}
    outputs = {"quantity": ["k", 1, "Quantity"]}
    generate(directory, book, {"tools": [
        tool("set_units", {"units": {"type": "number"}}, {"units": ["n", "Units", 0, 0]}, outputs),
        tool("read_units", {}, {}, outputs), tool("quote_units", {}, {}, outputs)]})
    with stdio(directory) as cli, server(directory, directory / "signed-zero", volatile.HOST) as url:
        for transport, client in [("stdio", cli), ("workerd", isolated(url, "A"))]:
            client.initialize()
            value = client.success("set_units", {"units": -0.0})["quantity"]
            assert value == ["number", "8000000000000000"], f"{transport}: -0.0 returned {value}"


def integer_limit(directory):
    spec = volatile.spec()
    limit = 2**53 + 1
    spec["tools"][0]["inputSchema"]["properties"]["units"]["exclusiveMaximum"] = limit
    generate(directory, volatile.BOOK, spec)
    with stdio(directory) as cli, server(directory, directory / "integer-limit", volatile.HOST) as url:
        results = {}
        for transport, client in [("stdio", cli), ("workerd", isolated(url, "A"))]:
            client.initialize()
            tool = next(t for t in client.tools() if t["name"] == "book_lots")
            assert tool["inputSchema"]["properties"]["units"]["exclusiveMaximum"] == limit
            results[transport] = client.call("book_lots", {"units": limit - 1})
        for transport, result in results.items():
            assert not result.get("isError"), f"{transport}: {limit - 1} < {limit}: {result['content']}"


def typed_number_literals(directory):
    spec = volatile.spec()
    integer = spec["tools"][0]
    number = copy.deepcopy(integer)
    number["name"] = "book_fractional_lots"
    number["inputSchema"]["properties"]["units"]["type"] = "number"
    spec["tools"].append(number)
    generate(directory, volatile.BOOK, spec)
    state = directory / "typed-literals"
    wide = 2**53 + 1
    with stdio(directory) as cli, server(directory, state, volatile.HOST) as url:
        for client in (cli, isolated(url, "A")):
            client.initialize()
            result = client.success(integer["name"], {"units": wide})
            assert result["exposure"] == volatile.num(float(wide) + 6)
            try:
                client.call(number["name"], {"units": wide})
            except RpcError as e:
                assert e.code == -32602, e
            else:
                raise AssertionError("number parameter did not refuse an inexact integer literal")
            assert client.success("review_lots_0", {}) == result
    (_, rows), = journals(state)
    assert len(rows) == 2 and rows[1]["ops"] == [
        {"op": "set", "sheet_id": 1, "row": 9, "col": 5, "input": str(wide)}]


def vancouver_midnight(directory):
    book = {"sheets": [[1, "Sheet1"]], "names": [], "cells": [
        [1, 1, 1, "UTC date"], [1, 1, 2, "=TODAY()"],
        [1, 2, 1, "Vancouver date"], [1, 2, 2, '=TODAY("America/Vancouver")']]}
    outputs = {"utc": ["k", 1, "UTC date"], "local": ["k", 1, "Vancouver date"]}
    generate(directory, book, {"tools": [tool(name, {}, {}, outputs)
                                         for name in ("get_dates", "review_dates", "quote_dates")]})
    host = {**volatile.HOST, "load": {**volatile.HOST["load"], "clock_ms": 1796110200000}}
    with stdio(directory, host) as cli, server(directory, directory / "vancouver", host) as url:
        dates = []
        for client in (cli, isolated(url, "A")):
            client.initialize()
            dates.append(client.success("get_dates", {}))
        assert dates[0] == dates[1] == dict.fromkeys(outputs, volatile.num(46357)), dates


def volatility(directory, seed):
    book, spec = volatile.BOOK, volatile.spec(8)
    read = f"quote_{seed:016x}"
    spec["tools"][1]["name"] = read
    generate(directory, book, spec)
    wide = {**volatile.HOST, "load": {**volatile.HOST["load"], "seed": 2**53 + 1}}
    with stdio(directory, wide) as cli, server(directory, directory / "wide-seed", wide) as url:
        for transport, client in [("stdio", cli), ("workerd", isolated(url, "A"))]:
            client.initialize()
            sample = client.success(read, {})["sample"]
            expected = volatile.values(wide["load"], 1, 10)["sample"]
            assert sample == expected, f"{transport} load seed {wide['load']['seed']}: {sample} != {expected}"
    updated = volatile.values(volatile.HOST["edit"], 2, 15)
    initial = volatile.values(volatile.HOST["load"], 1, 10)

    def open_book(c, expected):
        c.initialize()
        assert {t["name"] for t in c.tools()} == {t["name"] for t in spec["tools"]} | {"trace_cell"}
        assert c.success(read, {}) == expected

    with stdio(directory) as client:
        open_book(client, initial)
        assert client.success("book_lots", {"units": 9}) == updated
    state, fresh = directory / "volatile", directory / "volatile-replay"
    with server(directory, state, volatile.HOST) as url:
        open_book(isolated(url, "A"), initial)
        c = isolated(url, "B")
        open_book(c, initial)
        assert c.success("book_lots", {"units": 9}) == updated
    hist = expected_deltas([{"edits": book["cells"]}, {"edits": [[1, 9, 5, "9"]]}], volatile.HOST)
    check_journals(state, [hist[:1], hist])
    initial_hash = volatile.digest(volatile.HOST["load"], 1, 4)
    assert set(commitments(state).values()) == {initial_hash, volatile.digest(volatile.HOST["edit"], 2, 9)}
    journal_only(state, fresh)
    with server(directory, fresh, volatile.RESTART) as url:
        open_book(isolated(url, "A"), initial)
        c = isolated(url, "B")
        open_book(c, updated)
        assert c.success("book_lots", {"units": 8}) == volatile.values(volatile.RESTART["edit"], 3, 14)
    third, = expected_deltas([{"edits": [[1, 9, 5, "8"]]}], volatile.RESTART)
    check_journals(fresh, [hist[:1], [*hist, {**third, **volatile.RESTART["edit"], "tx_id": 3}]])
    assert set(commitments(fresh).values()) == {initial_hash, volatile.digest(volatile.RESTART["edit"], 3, 8)}
    generate(directory, book, volatile.spec(3))
    print("Volatile load and update replay OK; new update continues at tx 3")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    seed = int(os.environ["M6_SEED"])
    cases = prepare(seed, os.environ.get("M6_DEEP") == "1")
    for case in cases:
        print(f"{case['id']}: {len(case['book']['cells'])} cells, {len(case['stages'])} oracle stages")
    print("M6 external-client, DO referee and pristine oracle OK")
    if args.oracle_only:
        return
    print("==> Starting M6 candidate: build rmcp CLI")
    subprocess.run(["cargo", "build", "--release", "-p", "engine-facade-cli"], check=True)
    tree = subprocess.check_output(["cargo", "tree", "-e", "normal", "-p", "engine-facade-cli"], text=True)
    assert "rmcp v" in tree and "engine-facade v" in tree, "expected rmcp host for Rust facade core"
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        generation_checks(directory, cases[0])
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], check=True, cwd=WORKER)
        subprocess.run(["npm", "run", "build"], check=True, cwd=WORKER)
        for f in ["worker.mjs", "facade.wasm"]:
            shutil.copy(WORKER / "dist" / f, directory)
        subprocess.run(["node", HERE / "exports.mjs", directory / "facade.wasm"], check=True)
        signed_zero(directory)
        integer_limit(directory)
        typed_number_literals(directory)
        vancouver_midnight(directory)
        volatility(directory, seed)
        for case in cases:
            business(directory, case)
    print("M6 gate OK")


if __name__ == "__main__":
    main()
