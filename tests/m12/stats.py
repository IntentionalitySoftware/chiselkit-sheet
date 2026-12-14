"""M12 stats and digest step (docs/contracts/m12.md §3, §4): stats counts populated and formula cells
and tabs exactly as the grid shows them (spill children excluded, formatted blanks included),
reports the head, the head's recorded clock and the stored size; digest at every past tx equals
what head answered then, across restarts and snapshots; a revert to a tx reproduces its digest."""

import sys
import tempfile
from pathlib import Path

from harness import (HOST, Book, Failures, build, databases, populated_counts, serving, short, tables)

WRITES = [
    [{"ref": "A1", "input": "1"}, {"ref": "A2", "input": "=A1*2"}],
    [{"ref": "B1", "input": "=SEQUENCE(4)"}, {"op": "setFormat", "ref": "D1:D3", "format": "0.00"}],
    [{"op": "addSheet", "name": "Two"}, {"ref": "Two!A1", "input": "text"}, {"ref": "A1", "input": ""}],
    [{"op": "setFormat", "ref": "B2", "format": "0%"}, {"ref": "C5", "input": "=SUM(B1#)"}],
    [{"op": "deleteRows", "ref": "2:2"}, {"op": "insertColumns", "ref": "A:A"}],
    [{"op": "deleteSheet", "sheet": "Two"}, {"op": "defineName", "name": "Total", "scope": None, "definition": "=Sheet1!$D$4"}],
]


def check_stats(failures, label, book, clock):
    result = book.call("stats", {})
    if not failures.check(f"{label}: stats", result.ok, result.describe()):
        return None
    value = result.value
    grid = book.grid()
    head = book.head() or {}
    if isinstance(grid, str):
        failures.append(f"{label}: {grid}")
        return value
    cells, formulas = populated_counts(grid)
    failures.expect(f"{label}: stats keys", sorted(value), ["bytes", "cells", "formulaCells", "lastWriteMs", "sheets", "tx"])
    failures.expect(f"{label}: stats", {k: value.get(k) for k in ("tx", "cells", "formulaCells", "sheets", "lastWriteMs")},
                    {"tx": head.get("tx"), "cells": cells, "formulaCells": formulas, "sheets": len(grid.sheets),
                     "lastWriteMs": clock})
    failures.check(f"{label}: bytes is a positive integer", isinstance(value.get("bytes"), int) and value["bytes"] > 0,
                   short(value.get("bytes")))
    return value


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory, state = Path(tmp) / "run", Path(tmp) / "state"
        digests = {}
        final, grown, workbook = {}, {}, None
        with serving(directory, state=state) as (bridge, server), failures.guard("stats and digest"):
            book = Book(bridge)
            if True:
                check_stats(failures, "after create", book, HOST["load"]["clock_ms"])
                digests["0"] = (book.head() or {}).get("digest")
                for i, edits in enumerate(WRITES, 1):
                    done = book.apply(edits)
                    if not failures.check(f"write {i}", done.ok, done.describe()):
                        return failures.report("stats")
                    check_stats(failures, f"after write {i}", book, HOST["edit"]["clock_ms"])
                    digests[str(i)] = (book.head() or {}).get("digest")
                big = book.apply([{"ref": f"F{r}", "input": "x" * 2000} for r in range(1, 401)])
                failures.check("a large write", big.ok, big.describe())
                digests[str(len(WRITES) + 1)] = (book.head() or {}).get("digest")
                grown = book.call("stats", {}).value or {}
                for i in range(70):
                    book.apply([{"ref": "H1", "input": str(i)}])
                    digests[(book.head() or {}).get("tx")] = (book.head() or {}).get("digest")
                for tx, digest in sorted(digests.items(), key=lambda kv: int(kv[0])):
                    got = book.call("digest", {"at": tx})
                    failures.expect(f"digest at {tx}", got.value, {"tx": (book.head() or {}).get("tx"), "at": tx, "digest": digest})
                failures.expect("digest past the head", book.call("digest", {"at": "100000"}).code, "InvalidRequest")
                failures.expect("digest without at", book.call("digest", {}).code, "InvalidRequest")
                failures.expect("digest with a numeric at", book.call("digest", {"at": 1}).code, "InvalidRequest")
                failures.expect("stats with a field", book.call("stats", {"tx": "1"}).code, "InvalidRequest")
                reverted = book.call("revertTo", {"requestId": book.next_key(), "tx": "3"})
                failures.check("revertTo 3", reverted.ok, reverted.describe())
                failures.expect("after revertTo 3 the head digest is the digest at 3", (book.head() or {}).get("digest"),
                                digests["3"])
                failures.expect("tenancy: stats for another tenant", book.call("stats", {}, organization="org_x").code,
                                "TenantMismatch")
                failures.expect("tenancy: digest for another tenant", book.call("digest", {"at": "0"}, organization="org_x").code,
                                "TenantMismatch")
                unknown = Book(bridge, create=False)
                failures.expect("stats on an unknown workbook", unknown.call("stats", {}).code, "WorkbookNotFound")
                failures.expect("digest on an unknown workbook", unknown.call("digest", {"at": "0"}).code, "WorkbookNotFound")
                failures.expect("a viewer reads stats", book.call("stats", {}, role="viewer").ok, True)
                gone = Book(bridge)
                gone.call("destroy", {})
                failures.expect("stats after destroy", gone.call("stats", {}).code, "Deleted")
                failures.expect("digest after destroy", gone.call("digest", {"at": "0"}).code, "Deleted")
                workbook = book.id
                final = book.call("stats", {}).value or {}
        # bytes against the object's SQLite file: within a factor of two of the file's pages
        files = [p for p in databases(state) if "journal" in tables(p)] if workbook else []
        if failures.check("one workbook database", len(files) >= 1, [p.name for p in files]):
            size = max(p.stat().st_size for p in files)
            got = final.get("bytes") or 0
            failures.check(f"stats bytes {got} tracks the stored size {size} (within 2x)", size / 2 <= got <= size * 2)
            failures.check("bytes grew with the large write", (grown.get("bytes") or 0) > 400 * 2000)
        with serving(directory, state=state, fresh=False) as (bridge, server), failures.guard("after a restart"):
            book = Book(bridge, workbook, create=False)
            if True:
                for tx, digest in sorted(digests.items(), key=lambda kv: int(kv[0])):
                    got = book.call("digest", {"at": tx})
                    if (got.value or {}).get("digest") != digest:
                        failures.append(f"after a restart, digest at {tx}: {got.describe()}, expected {digest}")
                        break
                again = book.call("stats", {}).value or {}
                failures.expect("stats after a restart", {k: again.get(k) for k in ("tx", "cells", "formulaCells", "sheets", "lastWriteMs")},
                                {k: final.get(k) for k in ("tx", "cells", "formulaCells", "sheets", "lastWriteMs")})
    return failures.report("stats")


if __name__ == "__main__":
    sys.exit(main())
