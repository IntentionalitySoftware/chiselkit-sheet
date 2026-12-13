"""M9 verify round 2 (CHIS-88): typed limits in the Worker, beyond the gate's cases.

    python3 -B tests/m9/durable/verify_round2.py   # local workerd; exit 1 on any failure

m9.md §6.5: a text formula result longer than 32,767 characters ("REPT, & and the like") is
#VALUE!, as in Excel, and nothing reaches SQLITE_TOOBIG; §6 typed refusals: never an untyped 500.

1. CONCAT (like TEXTJOIN, CONCATENATE, SUBSTITUTE, REPLACE and ARRAYTOTEXT) is not capped: a
   cell can hold a 6.9 MB text. A keyed write whose tool output reads that cell stores the
   response as its receipt, one SQLite value over Durable Object SQLite's limit: HTTP 500 and
   SQLITE_TOOBIG, and every keyed retry fails the same way. Excel: CONCAT and TEXTJOIN return
   #VALUE! when "the resulting string exceeds 32767 characters (cell limit)" (Microsoft support,
   CONCAT function and TEXTJOIN function).
2. The receipt itself has no typed bound. With every cell inside Excel's limit, a tool with 20
   outputs of 32,760 CHAR(1) characters answers about 8.5 MB (each control character is a
   6-byte escape in structuredContent and a 7-byte one in the text content), so the receipt
   INSERT fails with SQLITE_TOOBIG and the client gets an untyped 500. 16 outputs (6.8 MB) pass.
"""

import sys
import tempfile
from pathlib import Path

from common import Failures, build, call, databases, generate, server, stage, tables

BOOK = {"sheets": [[1, "Sheet1"], [2, "Inputs"]], "names": [["Count", "Inputs!$B$2"]],
        "cells": [[1, 1, 1, "Text probe summary"],
                  [1, 3, 1, "Probe A"], [1, 3, 2, "=Inputs!B2*2"],
                  [1, 4, 1, "Probe B"], [1, 4, 2, "=CONCAT(SEQUENCE(Inputs!B2))"],
                  [2, 1, 1, "Workbook name"], [2, 1, 2, "Current setting"],
                  [2, 2, 1, "Count"], [2, 2, 2, "3"]]}
OUT = {"count": ["k", 1, "Probe A"], "joined": ["k", 1, "Probe B"]}


def tool(name, props, writes):
    return {"name": name, "description": name.replace("_", " ") + ".", "inputSchema": {
        "type": "object", "properties": props, "required": list(props), "additionalProperties": False},
        "writes": writes, "outputs": OUT}


SPEC = {"tools": [tool("set_count", {"count": {"type": "integer", "minimum": 1, "maximum": 1000000}},
                       {"count": ["n", "Count", 0, 0]}),
                  tool("read_text", {}, {}), tool("read_text_again", {}, {})]}
VALUE = ["error", "#VALUE!"]


def result(body):
    return body["result"]["structuredContent"] if isinstance(body, dict) and "result" in body else body


def main():
    failures = Failures()
    build()
    concat_cap(failures)
    receipt_size(failures)
    return failures.report("verify round 2 limits")


def concat_cap(failures):
    print("==> a CONCAT result over 32,767 characters")
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code, error = generate(directory, BOOK, SPEC)
        assert code == 0, error
        stage(directory)
        state = directory / "state"
        with server(directory, state, log=directory / "workerd.log") as url:
            status, body, _ = call(url, "set_count", {"count": 9000}, rid=1)
            got = result(body)
            failures.expect("a 34,893-character CONCAT is #VALUE! (Excel's cell limit)",
                            (status, got.get("joined") if isinstance(got, dict) else got), (200, VALUE))
            rows = len(tables(databases(state)[0]).get("journal", []))
            status, body, _ = call(url, "set_count", {"count": 1000000}, rid=2)
            failures.check("a keyed write whose output is a 6.9 MB CONCAT answers 200, never an untyped 500",
                           status == 200, f"{status} {str(body)[:300]}")
            got = result(body)
            failures.expect("its output is #VALUE!", got.get("joined") if isinstance(got, dict) else got, VALUE)
            status, body, _ = call(url, "set_count", {"count": 1000000}, rid=2)
            failures.check("its keyed retry answers 200", status == 200, f"{status} {str(body)[:300]}")
        log = (directory / "workerd.log").read_text(errors="replace")
        failures.check("nothing reaches SQLITE_TOOBIG", "SQLITE_TOOBIG" not in log and "too big" not in log.lower(),
                       [line for line in log.splitlines() if "TOOBIG" in line or "too big" in line.lower()][:3])
        failures.expect("the keyed write committed exactly one row",
                        len(tables(databases(state)[0]).get("journal", [])), rows + 1)


def receipt_size(failures, outputs=20):
    print(f"==> a keyed write with {outputs} outputs of 32,760 control characters (every cell within Excel's limit)")
    cells = [[1, 1, 1, "Text probe summary"], [1, 3, 1, "Probe A"], [1, 3, 2, "=Inputs!B2*2"]]
    out = {"count": ["k", 1, "Probe A"]}
    for i in range(outputs):
        cells += [[1, 4 + i, 1, f"Probe T{i}"], [1, 4 + i, 2, f'=REPT(CHAR(1),Inputs!B2)&"{i}"']]
        out[f"t{i}"] = ["k", 1, f"Probe T{i}"]
    cells += [[2, 1, 1, "Workbook name"], [2, 1, 2, "Current setting"], [2, 2, 1, "Count"], [2, 2, 2, "3"]]
    book = {"sheets": [[1, "Sheet1"], [2, "Inputs"]], "names": [["Count", "Inputs!$B$2"]], "cells": cells}

    def wide(name, props, writes):
        return {**tool(name, props, writes), "outputs": out}
    spec = {"tools": [wide("set_count", {"count": {"type": "integer", "minimum": 1, "maximum": 32760}},
                           {"count": ["n", "Count", 0, 0]}),
                      wide("read_texts", {}, {}), wide("read_texts_again", {}, {})]}
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code, error = generate(directory, book, spec)
        assert code == 0, error
        stage(directory)
        state = directory / "state"
        with server(directory, state, log=directory / "workerd.log") as url:
            status, body, _ = call(url, "set_count", {"count": 32760}, rid=1)
            denied = isinstance(body, dict) and ("error" in body or body.get("result", {}).get("isError") is True)
            failures.check("the keyed write answers 200 (a result or a typed denial), never an untyped 500",
                           status == 200, f"{status} {str(body)[:200]}")
            status, body, _ = call(url, "set_count", {"count": 32760}, rid=1)
            failures.check("its keyed retry answers 200", status == 200, f"{status} {str(body)[:200]}")
        log = (directory / "workerd.log").read_text(errors="replace")
        failures.check("nothing reaches SQLITE_TOOBIG", "SQLITE_TOOBIG" not in log,
                       [line[-160:] for line in log.splitlines() if "TOOBIG" in line][:2])
        journal = len(tables(databases(state)[0]).get("journal", []))
        failures.expect("a write that answered commits exactly one row, a denial none", journal, 1 if denied else 2)


if __name__ == "__main__":
    sys.exit(main())
