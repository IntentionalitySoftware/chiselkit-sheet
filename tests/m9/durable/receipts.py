"""M9 §6.5 bounded results (CHIS-88 verify round 2, Noggin rulings 4 and 5): a text producer's
result past 32,767 characters is #VALUE! in the Worker too, and a keyed write's acknowledgement
is stored in parts of at most 8,000,000 bytes, committed exactly once, up to the documented hard
bound of 10 MiB; above it the write is refused atomically with a typed 409 `ResultTooLarge`,
and so is its keyed retry. Never SQLITE_TOOBIG, never an untyped 500.

    python3 -B tests/m9/durable/receipts.py   # local workerd; exit 1 on any failure

Folds in m9-verify-1 80b2ca4's tests/m9/durable/verify_round2.py (CHIS-88 #4b and #5).
"""

import json
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from common import (REQUEST_ID, ROW_LIMIT, Failures, build, call, databases, generate, largest_value, server, stage,
                    tables, typed)

BOUND = 10 * 2**20
CELL = 32_760
VALUE = ["error", "#VALUE!"]


def keyed(url, name, arguments, rid, path="/mcp/book"):
    """One keyed tools/call: (status, raw body bytes, content type)."""
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": arguments, "_meta": {REQUEST_ID: rid}}}
    request = Request(url + path, method="POST", data=json.dumps(message).encode(), headers={
        "accept": "application/json, text/event-stream", "content-type": "application/json"})
    try:
        with urlopen(request, timeout=600) as reply:
            return reply.status, reply.read(), reply.headers.get("content-type", "")
    except HTTPError as error:
        return error.code, error.read(), error.headers.get("content-type", "")


def parsed(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return raw[:300]


def structured(raw):
    body = parsed(raw)
    return body["result"]["structuredContent"] if isinstance(body, dict) and "result" in body else body


def text(v):
    return v[1] if isinstance(v, list) and len(v) == 2 and v[0] == "text" else v if isinstance(v, str) else ""


def word(i):
    """A label word per output: labels that differ only in digits are records, not lines."""
    letters = ""
    for _ in range(3):
        i, r = divmod(i, 26)
        letters = "abcdefghijklmnopqrstuvwxyz"[r] + letters
    return "T" + letters


def book_and_spec(outputs, formula, maximum):
    """Sheet1 row 3 `count` (=B2*2) and one row per text output (a described sheet holds at most
    120 handles, so at most 118 outputs); Inputs!B2 is the written count."""
    assert outputs <= 118
    cells = [[1, 1, 1, "Text probe summary"], [1, 3, 1, "Probe A"], [1, 3, 2, "=Inputs!B2*2"]]
    out = {"count": ["k", 1, "Probe A"]}
    for i in range(outputs):
        cells += [[1, 4 + i, 1, f"Probe {word(i)}"], [1, 4 + i, 2, formula.format(i=i)]]
        out[f"t{i}"] = ["k", 1, f"Probe {word(i)}"]
    cells += [[2, 1, 1, "Workbook name"], [2, 1, 2, "Current setting"], [2, 2, 1, "Count"], [2, 2, 2, "3"]]
    book = {"sheets": [[1, "Sheet1"], [2, "Inputs"]], "names": [["Count", "Inputs!$B$2"]], "cells": cells}

    def tool(name, props, writes):
        return {"name": name, "description": name.replace("_", " ") + ".", "inputSchema": {
            "type": "object", "properties": props, "required": list(props), "additionalProperties": False},
            "writes": writes, "outputs": out}
    spec = {"tools": [tool("set_count", {"count": {"type": "integer", "minimum": 1, "maximum": maximum}},
                           {"count": ["n", "Count", 0, 0]}),
                      tool("read_texts", {}, {}), tool("read_texts_again", {}, {})]}
    return book, spec


def journal(state):
    return len(tables(databases(state)[0]).get("journal", []))


def toobig(log):
    return [line[-160:] for line in log.splitlines() if "TOOBIG" in line or "too big" in line.lower()][:3]


def concat_cap(failures):
    """CHIS-88 #4b: a CONCAT output over 32,767 characters is #VALUE!, so its write answers 200."""
    print("==> a CONCAT output over 32,767 characters (CHIS-88 #4b)")
    book, spec = book_and_spec(1, "=CONCAT(SEQUENCE(Inputs!B2))", 1_000_000)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code, error = generate(directory, book, spec)
        assert code == 0, error
        stage(directory)
        state = directory / "state"
        with server(directory, state, log=directory / "workerd.log") as url:
            status, raw, _ = keyed(url, "set_count", {"count": 9000}, rid=1)
            got = structured(raw)
            failures.expect("a 34,893-character CONCAT is #VALUE! (Excel's cell limit)",
                            (status, got.get("t0") if isinstance(got, dict) else got), (200, VALUE))
            rows = journal(state)
            status, raw, _ = keyed(url, "set_count", {"count": 1000000}, rid=2)
            failures.expect("a keyed write whose output is a 6.9 MB CONCAT answers 200 with #VALUE!",
                            (status, (structured(raw) or {}).get("t0") if status == 200 else raw[:300]), (200, VALUE))
            again = keyed(url, "set_count", {"count": 1000000}, rid=2)
            failures.expect("its keyed retry answers the stored acknowledgement byte for byte", again[:2], (status, raw))
        failures.check("nothing reaches SQLITE_TOOBIG", not toobig((directory / "workerd.log").read_text(errors="replace")),
                       toobig((directory / "workerd.log").read_text(errors="replace")))
        failures.expect("the keyed write committed exactly one row", journal(state), rows + 1)


def large_receipt(failures, outputs=20):
    """CHIS-88 #5: every cell within Excel's limit, an acknowledgement of about 8.5 MB (each CHAR(1)
    escapes to 6 bytes in structuredContent and 7 in the text content): stored in parts, exactly once."""
    assert ROW_LIMIT < acknowledgement(outputs) < BOUND
    print(f"==> a keyed write with {outputs} outputs of {CELL:,} control characters (CHIS-88 #5)")
    book, spec = book_and_spec(outputs, '=REPT(CHAR(1),Inputs!B2)&"{i}"', CELL)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code, error = generate(directory, book, spec)
        assert code == 0, error
        stage(directory)
        state = directory / "state"
        with server(directory, state, log=directory / "workerd.log") as url:
            status, raw, kind = keyed(url, "set_count", {"count": CELL}, rid=1)
            failures.check("the keyed write answers 200 with its result (under the 10 MiB bound)",
                           status == 200 and "result" in (parsed(raw) if isinstance(parsed(raw), dict) else {}),
                           f"{status} {raw[:200]}")
            failures.check(f"its acknowledgement is over one 8,000,000-byte value and within {BOUND:,} bytes",
                           ROW_LIMIT < len(raw) <= BOUND, f"{len(raw):,} bytes")
            got = structured(raw)
            if isinstance(got, dict):
                failures.expect("every output is whole", sorted(len(text(got.get(f"t{i}"))) for i in range(outputs)),
                                sorted(CELL + len(str(i)) for i in range(outputs)))
            again = keyed(url, "set_count", {"count": CELL}, rid=1)
            failures.expect("its keyed retry returns the stored acknowledgement byte for byte", again[:2], (status, raw))
        rows = journal(state)
        with server(directory, state, log=directory / "workerd-restart.log") as url:
            after = keyed(url, "set_count", {"count": CELL}, rid=1)
            failures.expect("after a restart the keyed retry returns the same bytes", after[:2], (status, raw))
        log = "".join((directory / n).read_text(errors="replace") for n in ("workerd.log", "workerd-restart.log"))
        failures.check("nothing reaches SQLITE_TOOBIG", not toobig(log), toobig(log))
        failures.expect("the keyed write committed exactly one row", (rows, journal(state)), (2, 2))
        size, table = largest_value(databases(state)[0])
        failures.check(f"every stored value is at most {ROW_LIMIT:,} bytes", size <= ROW_LIMIT, f"{size:,} in {table}")


def acknowledgement(outputs):
    """The escaped size of `outputs` CHAR(1) texts of CELL+3 characters in an acknowledgement: each
    control character is 6 bytes in structuredContent and 7 in the text content."""
    return outputs * (CELL + 3) * 13


def over_bound(failures, outputs):
    """Every cell within Excel's limit, an acknowledgement over the 10 MiB hard bound: refused
    atomically, before the oversized acknowledgement is stored (or, at 40 MB, kills the isolate)."""
    print(f"==> a keyed write with {outputs} outputs of {CELL:,} control characters "
          f"(about {acknowledgement(outputs) / 1e6:.1f} MB acknowledged, over {BOUND:,} bytes)")
    book, spec = book_and_spec(outputs, '=REPT(CHAR(1),Inputs!B2)&"{i:03d}"', CELL)
    assert acknowledgement(outputs) > BOUND
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code, error = generate(directory, book, spec)
        assert code == 0, error
        stage(directory)
        state = directory / "state"
        with server(directory, state, log=directory / "workerd.log") as url:
            status, _, _ = call(url, "set_count", {"count": 5})
            failures.expect("a small unkeyed write answers 200", status, 200)
            before = journal(state)
            status, raw, kind = keyed(url, "set_count", {"count": CELL}, rid=2)
            failures.check("the oversized keyed write is refused with a typed 409 ResultTooLarge",
                           typed(status, parsed(raw), "ResultTooLarge") and kind.startswith("application/json"),
                           f"{status} {kind} {raw[:200]}")
            status, raw, kind = keyed(url, "set_count", {"count": CELL}, rid=2)
            failures.check("its keyed retry gets the same typed answer",
                           typed(status, parsed(raw), "ResultTooLarge"), f"{status} {raw[:200]}")
            status, body, _ = call(url, "read_texts", {})
            got = body["result"]["structuredContent"] if isinstance(body, dict) and "result" in body else body
            failures.expect("the workbook still holds the last committed count",
                            (status, got.get("count") if isinstance(got, dict) else str(got)[:200]),
                            (200, ["number", "4024000000000000"]))
        log = (directory / "workerd.log").read_text(errors="replace")
        failures.check("nothing reaches SQLITE_TOOBIG", not toobig(log), toobig(log))
        failures.expect("nothing committed: no journal row, no receipt", journal(state), before)
        stored = {n: len(rows) for n, rows in tables(databases(state)[0]).items() if "receipt" in n and rows}
        failures.expect("no receipt was stored for the refused key", stored, {})


def main():
    failures = Failures()
    build()
    concat_cap(failures)
    large_receipt(failures)
    over_bound(failures, 26)
    over_bound(failures, 96)
    return failures.report("receipts")


if __name__ == "__main__":
    sys.exit(main())
