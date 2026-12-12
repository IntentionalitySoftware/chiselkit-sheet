"""M9 §6.5 typed limits: cell text (Excel's 32,767 characters), M8 delta size,
and the generator's load-row limit, each a documented error code; never
SQLITE_TOOBIG or an untyped 500 (CHIS-81 F5/F6)."""

import json
import sys
import tempfile
from pathlib import Path

from common import (HOST, ROOT, ROW_LIMIT, Failures, build, call, databases, generate, largest_value, server,
                    stage, tables)

sys.path.insert(0, str(ROOT / "tests/m8"))
from hosts import DEFAULTS, Peer  # noqa: E402

MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
CELL = 32_767
DELTA = 4 * 2**20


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

    def tool(name, props, writes):
        return {"name": name, "description": name.replace("_", " ") + ".", "inputSchema": {
            "type": "object", "properties": props, "required": list(props), "additionalProperties": False},
            "writes": writes, "outputs": out}
    spec = {"tools": [tool("set_key", {"key": {"type": "integer", "minimum": 1, "maximum": rows}},
                           {"key": ["n", "LookupKey", 0, 0]}),
                      tool("set_scale", {"scale": {"type": "number", "minimum": 0, "maximum": 10}},
                           {"scale": ["n", "ScaleFactor", 0, 0]}),
                      tool("read_quote", {}, {})]}
    return book, spec


NOTE_BOOK = {"sheets": [[1, "Sheet1"], [2, "Inputs"]], "names": [["Note", "Inputs!$B$2"]],
             "cells": [[1, 1, 1, "Note summary"], [1, 3, 1, "Length"], [1, 3, 2, "=LEN(Inputs!B2)"],
                       [2, 1, 1, "Workbook name"], [2, 1, 2, "Current setting"],
                       [2, 2, 1, "Note"], [2, 2, 2, "draft"]]}


def note_tool(name, props, writes):
    return {"name": name, "description": name.replace("_", " ") + ".", "inputSchema": {
        "type": "object", "properties": props, "required": list(props), "additionalProperties": False},
        "writes": writes, "outputs": {"length": ["k", 1, "Length"]}}


NOTE_SPEC = {"tools": [note_tool("set_note", {"note": {"type": "string"}}, {"note": ["n", "Note", 0, 0]}),
                       note_tool("read_note", {}, {}), note_tool("read_note_again", {}, {})]}


def number(x):
    import struct
    return ["number", struct.pack(">d", float(x)).hex()]


def refused(body, code):
    """A denial per M6: a JSON-RPC error or an isError result, naming the code."""
    if not isinstance(body, dict):
        return False
    if "error" in body:
        return code in json.dumps(body["error"])
    result = body.get("result", {})
    return result.get("isError") is True and code in json.dumps(result.get("content"))


def facade_limits(failures):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        print("==> generator: a load row over the limit is a typed refusal")
        book, spec = lookup_book(150_000)
        code, error = generate(directory, book, spec)
        failures.check("150k-cell bundle refused with LoadRowTooLarge",
                       code != 0 and isinstance(error, dict) and error.get("code") == "LoadRowTooLarge", (code, error))
        failures.check("no artifact for a refused bundle", not (directory / "bundle.json").exists())
        book, spec = lookup_book(99_000)
        code, error = generate(directory, book, spec)
        failures.expect("99k-cell bundle generates", (code, error), (0, None))
        if code == 0:
            stage(directory)
            state = directory / "big"
            with server(directory, state) as url:
                status, body, _ = call(url, "read_quote", {})
            failures.expect("99k-cell bundle serves", status, 200)
            size, where = largest_value(databases(state)[0])
            failures.check(f"largest stored value <= {ROW_LIMIT} bytes", size <= ROW_LIMIT, f"{size} in {where}")

        print("==> facade: cell text over 32,767 characters is a typed denial")
        assert generate(directory, NOTE_BOOK, NOTE_SPEC)[0] == 0
        stage(directory)
        state = directory / "note"
        with server(directory, state) as url:
            status, body, _ = call(url, "set_note", {"note": "x" * CELL})
            got = body.get("result", {}).get("structuredContent") if isinstance(body, dict) else body
            failures.expect("a 32,767-character note", (status, got), (200, {"length": number(CELL)}))
            rows = len(tables(databases(state)[0]).get("journal", []))
            status, body, _ = call(url, "set_note", {"note": "x" * (CELL + 1)})
            failures.check("a 32,768-character note is denied with CellTooLong", status == 200 and refused(body, "CellTooLong"),
                           f"{status} {str(body)[:300]}")
        failures.expect("a denied note commits nothing", len(tables(databases(state)[0]).get("journal", [])), rows)


def session_limits(failures):
    for kind in ("native", "node"):
        print(f"==> M8 sessions on {kind}: CellTooLong and DeltaTooLarge")
        with tempfile.TemporaryDirectory() as tmp:
            try:
                with Peer(kind, Path(tmp) / kind, MODULE) as peer:
                    handle = peer.call("create", **DEFAULTS)["handle"]

                    def apply(edits):
                        packet = {"request": json.dumps({"op": "apply", "handle": handle, "edits": edits, **DEFAULTS}),
                                  "file": [], "save": None}
                        return peer.send(packet)["result"]
                    ok = apply([{"ref": "A1", "input": "x" * CELL}])
                    failures.check(f"{kind}: 32,767 characters accepted", "ok" in ok, str(ok)[:200])
                    tx = int(ok["ok"]["diff"]["tx_id"]) if "ok" in ok else None
                    failures.expect(f"{kind}: 32,768 characters", apply([{"ref": "A2", "input": "x" * (CELL + 1)}]),
                                    {"error": "CellTooLong"})
                    failures.expect(f"{kind}: a long text inside a valid batch refuses the batch",
                                    apply([{"ref": "A3", "input": "1"}, {"ref": "A4", "input": "y" * (CELL + 1)}]),
                                    {"error": "CellTooLong"})
                    big = [{"ref": f"B{i}", "input": "z" * 16_000} for i in range(1, 501)]
                    failures.expect(f"{kind}: an 8 MB delta", apply(big), {"error": "DeltaTooLarge"})
                    small = apply(big[:100])
                    failures.check(f"{kind}: a 1.6 MB delta is accepted", "ok" in small, str(small)[:200])
                    if tx is not None and "ok" in small:
                        failures.expect(f"{kind}: refusals consume no transaction", int(small["ok"]["diff"]["tx_id"]),
                                        tx + 1)
                        failures.check(f"{kind}: the accepted delta is within {DELTA} bytes",
                                       len(json.dumps(small["ok"]["delta"])) <= DELTA)
                    whole = peer.call("read", handle=handle, ref="A1", limit=1, formulas=False)["values"]
                    failures.check(f"{kind}: the 32,767-character text reads back whole",
                                   whole == [[["text", "x" * CELL]]], str(whole)[:200])
                    texts = apply([{"ref": "C1", "input": '=LEN(REPT("x",32767))'},
                                   {"ref": "C2", "input": '=REPT("x",32768)'},
                                   {"ref": "C3", "input": '=LEN(REPT("x",32767)&"x")'}])
                    failures.check(f"{kind}: text formulas apply", "ok" in texts, str(texts)[:200])
                    got = peer.call("read", handle=handle, ref="C1:C3", limit=3, formulas=False)["values"]
                    failures.expect(f"{kind}: a text result over 32,767 characters is #VALUE!", got,
                                    [[number(CELL)], [["error", "#VALUE!"]], [["error", "#VALUE!"]]])
            except Exception as error:
                failures.append(f"{kind}: session host failed: {type(error).__name__}: {str(error)[:200]}")


def main():
    failures = Failures()
    build()
    facade_limits(failures)
    session_limits(failures)
    return failures.report("limits")


if __name__ == "__main__":
    sys.exit(main())
