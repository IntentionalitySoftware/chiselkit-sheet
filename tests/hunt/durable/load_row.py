"""Hunt 2 regression: a bundle the generator accepts can have a load row SQLite will not store.

The load batch (every authored cell as a RowDelta op, ~66 bytes per cell here) is journal row 1.
Durable Object SQLite refuses a string, BLOB or row over 8 MB
(https://developers.cloudflare.com/durable-objects/platform/limits/, "SQL storage limits"), and local
workerd enforces the same limit. A 150,016-cell lookup book (3.7 MB bundle) produces a 9.9 MB load
row, so every request to every object answers an untyped HTTP 500 (SQLITE_TOOBIG). Nothing
acknowledged is lost, but generation should refuse the bundle or the host should fail with a typed,
documented error.

  python3 -Bu tests/hunt/durable/load_row.py          # 150k cells: FAILS at a87ef43
  python3 -Bu tests/hunt/durable/load_row.py --twin   # 120k cells (8.0 MB load row): passes

Needs target/release/engine-facade-cli, facade/worker/dist and workerd (scripts/verify-m6.sh).
"""
import json, shutil, subprocess, sys, tempfile, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tests/m6"))
import host as m6host  # noqa: E402


def lookup_book(cells):
    rows = cells // 3
    data = [[2, 1, 1, "Key"], [2, 1, 2, "Value"], [2, 1, 3, "Scaled"]]
    for i in range(2, rows + 2):
        data += [[2, i, 1, str(i - 1)], [2, i, 2, str((i * 37) % 1000 + 0.25)], [2, i, 3, f"=B{i}*Inputs!$B$3"]]
    book = {"sheets": [[1, "Sheet1"], [2, "Data"], [3, "Inputs"]],
            "names": [["LookupKey", "Inputs!$B$2"], ["ScaleFactor", "Inputs!$B$3"]],
            "cells": [[1, 1, 1, "Lookup quote summary"],
                      [1, 3, 1, "Quoted value"], [1, 3, 2, "=VLOOKUP(Inputs!B2,Data!A:C,3,FALSE)"],
                      [3, 1, 1, "Workbook name"], [3, 1, 2, "Current setting"],
                      [3, 2, 1, "Lookup key"], [3, 2, 2, "7"], [3, 3, 1, "Scale factor"], [3, 3, 2, "1.5"]] + data}
    out = {"quoted_value": ["k", 1, "Quoted value"]}
    tool = lambda name, props, writes: {"name": name, "description": name.replace("_", " ") + ".", "inputSchema": {
        "type": "object", "properties": props, "required": list(props), "additionalProperties": False},
        "writes": writes, "outputs": out}
    spec = {"tools": [tool("set_key", {"key": {"type": "integer", "minimum": 1, "maximum": rows}}, {"key": ["p", 3, "LookupKey"]}),
                      tool("set_scale", {"scale": {"type": "number", "minimum": 0, "maximum": 10}}, {"scale": ["p", 3, "ScaleFactor"]}),
                      tool("read_quote", {}, {})]}
    return book, spec


def main():
    cells = 120_000 if sys.argv[1:] == ["--twin"] else 150_000
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        book, spec = lookup_book(cells)
        (directory / "book.json").write_text(json.dumps(book))
        (directory / "app.facade.json").write_text(json.dumps(spec))
        subprocess.run([ROOT / "target/release/engine-facade-cli", "generate", "--book", directory / "book.json",
                        "--facade", directory / "app.facade.json", "--out", directory / "bundle.json", "--budget", "1000000"],
                       check=True, capture_output=True)
        for name in ("worker.mjs", "facade.wasm"):
            shutil.copy(ROOT / "facade/worker/dist" / name, directory / name)
        with m6host.server(directory, directory / "state", {"load": {"clock_ms": 0, "seed": 1}, "edit": {"clock_ms": 0, "seed": 2}}) as url:
            request = urllib.request.Request(url + "/mcp/book", method="POST", data=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_quote", "arguments": {}}}).encode(),
                headers={"accept": "application/json, text/event-stream", "content-type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=300) as response:
                    status, body = response.status, response.read().decode()
            except urllib.error.HTTPError as error:
                status, body = error.code, error.read().decode()
    if status == 200:
        print(f"PASS: {cells} cells load and serve")
        return
    try:
        code = json.loads(body).get("code")
    except ValueError:
        code = None
    assert code, f"{cells}-cell bundle was generated, but the first request fails untyped: {status} {body[:80]!r}"
    print(f"PASS: typed refusal {code}")


if __name__ == "__main__":
    main()
