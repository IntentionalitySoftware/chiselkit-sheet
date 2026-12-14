"""M12 limits step (docs/contracts/m12.md §7): maxSheets, maxFormulaCells and maxCells hold for every
write (open, apply, revertTo, importCsv, fork), refusing only growth past a limit with
WorkbookTooLarge { limit, max } and committing nothing; exactly at a limit is allowed; spill children
do not count and formatted blanks do; a workbook at the limits still edits, recalculates and cold
opens within the hang ceilings; and an over-limit workbook written by the M10 release is never
locked, only kept from growing."""

import sys
import tempfile
from pathlib import Path

from harness import (LIMIT_COLD_CEILING_MS, LIMIT_EDIT_CEILING_MS, Book, Failures, L, Workerd, b, build, csv_bytes, details,
                     hooked, m10_dist, new_workbook, serving, stage, target_ctx)


def refused(failures, label, result, limit):
    failures.expect(label, result.code, "WorkbookTooLarge")
    if result.code == "WorkbookTooLarge":
        failures.expect(f"{label}: details", {k: (details(result) or {}).get(k) for k in ("limit", "max")},
                        {"limit": limit, "max": L[limit]})


def book_csv(cells, formulas, width=20):
    """cells populated cells in rows of width; the first formulas of them formulas."""
    rows, n = [], 0
    while n < cells:
        row = []
        for _ in range(min(width, cells - n)):
            row.append(f"=ROW()*{len(row) + 1}" if n < formulas else str(n))
            n += 1
        rows.append(row)
    return csv_bytes(rows), len(rows), width


def sheets(failures, bridge):
    book = Book(bridge)
    done = book.apply([{"op": "addSheet", "name": f"T{i}"} for i in range(2, L["maxSheets"] + 1)])
    failures.check("a workbook with exactly maxSheets tabs", done.ok, done.describe())
    key = book.key + 1
    refused(failures, "one tab more", book.call("apply", {"requestId": key, "edits": [{"op": "addSheet", "name": "One"}]}),
            "maxSheets")
    failures.expect("the refused key stays unused", book.call("apply", {"requestId": key, "edits": [{"ref": "A1", "input": "1"}]}).ok,
                    True)
    book.key = key
    swap = book.apply([{"op": "deleteSheet", "sheet": "T2"}, {"op": "addSheet", "name": "T2b"}])
    failures.check("deleting and adding a tab at the limit", swap.ok, swap.describe())
    return book


def formulas(failures, bridge):
    data, rows, width = book_csv(L["maxFormulaCells"], L["maxFormulaCells"])
    book = Book(bridge, create=False)
    opened = book.call("open", {"format": "csv", "bytes": b(data)})
    if not failures.check("open a CSV with exactly maxFormulaCells formulas", opened.ok, opened.describe()):
        return
    stats = book.call("stats", {}).value or {}
    failures.expect("stats at the formula limit", stats.get("formulaCells"), L["maxFormulaCells"])
    far = f"A{rows + 5}"
    refused(failures, "one formula more", book.apply([{"ref": far, "input": "=1"}]), "maxFormulaCells")
    failures.check("replacing a formula at the limit", book.apply([{"ref": "A1", "input": "=2+2"}]).ok)
    failures.check("a literal at the formula limit", book.apply([{"ref": far, "input": "5"}]).ok)
    failures.check("turning a formula into a literal", book.apply([{"ref": "A1", "input": "4"}]).ok)
    failures.check("then one formula more", book.apply([{"ref": far, "input": "=A1"}]).ok)
    refused(failures, "an import adding a formula", book.call("importCsv", {"requestId": book.next_key(), "ref": f"B{rows + 5}",
                                                                               "bytes": b(b"=1")}), "maxFormulaCells")
    refused(failures, "an open over maxFormulaCells",
            Book(bridge, create=False).call("open", {"format": "csv", "bytes": b(book_csv(L["maxFormulaCells"] + 1,
                                                                                         L["maxFormulaCells"] + 1)[0])}),
            "maxFormulaCells")
    spill = book.apply([{"ref": far, "input": "=SEQUENCE(50)"}])
    failures.check("a spilling formula replacing one is one formula cell", spill.ok, spill.describe())


def cells(failures, tmp):
    data, rows, width = book_csv(L["maxCells"], 0)
    with serving(tmp / "cells", state=tmp / "cells-state") as (bridge, server):
        book = Book(bridge, create=False)
        opened = book.call("open", {"format": "csv", "bytes": b(data)})
        if not failures.check("open a CSV with exactly maxCells cells", opened.ok, opened.describe()):
            return
        failures.expect("stats at the cell limit", (book.call("stats", {}).value or {}).get("cells"), L["maxCells"])
        far = f"A{rows + 3}"
        refused(failures, "one cell more", book.apply([{"ref": far, "input": "1"}]), "maxCells")
        refused(failures, "a formatted blank more", book.apply([{"op": "setFormat", "ref": far, "format": "0.00"}]), "maxCells")
        failures.check("formatting a populated cell", book.apply([{"op": "setFormat", "ref": "A1:B2", "format": "0.00"}]).ok)
        failures.check("editing in place", book.apply([{"ref": "A1", "input": "=SEQUENCE(20)"}]).ok)
        cleared = book.apply([{"ref": f"{c}1", "input": ""} for c in "BCDEFGHIJ"])
        failures.check("clearing at the limit", cleared.ok, cleared.describe())
        spill = book.call("read", {"ref": "A1:A20", "spills": True})
        failures.check("a spill filled cleared cells", spill.ok, spill.describe())
        failures.check("a cell more after clearing", book.apply([{"ref": far, "input": "1"}]).ok)
        refill = book.apply([{"ref": f"{c}1", "input": "2"} for c in "BCDEFGHIJ"])
        refused(failures, "refilling past the limit", refill, "maxCells")
        tx = (book.head() or {}).get("tx")
        shrink = book.apply([{"op": "deleteRows", "ref": f"{rows}:{rows}"}])
        failures.check("deleting a row at the limit", shrink.ok, shrink.describe())
        grow = book.apply([{"ref": f"{c}{rows + 3}", "input": "1"} for c in "BCDEFGHIJKLMNOPQRS"])
        failures.check("growing into the freed room", grow.ok, grow.describe())
        failures.check("a revertTo to an earlier state within the limit",
                       book.call("revertTo", {"requestId": book.next_key(), "tx": tx}).ok)
        failures.check("a fork at the limit", bridge.call("fork", book.ctx(), {"requestId": 1, "target": target_ctx()}).ok)
        full = book.apply([{"ref": "B5", "input": "=SUM(A:A)"}])
        failures.check("a whole-column formula at the limit", full.ok and full.ms <= LIMIT_EDIT_CEILING_MS,
                       f"{full.describe()[:200]} in {full.ms} ms")
    server = Workerd(tmp / "cells", tmp / "cells-state")
    bridge = server.start()
    try:
        first = Book(bridge, book.id, create=False).call("read", {"ref": "A1:J10"})
        failures.check(f"cold open at the cell limit within {LIMIT_COLD_CEILING_MS} ms", first.ok and first.ms <= LIMIT_COLD_CEILING_MS,
                       f"{first.describe()[:200]} in {first.ms} ms")
    finally:
        server.stop()


def recalculation(failures, tmp):
    """At maxFormulaCells formulas that all depend on one input: an edit and a cold open within the ceilings."""
    rows = L["maxFormulaCells"] // 5
    lines = [["1.5", "=A1*$Z$1", "=B1+A1", "=IF(C1>2,C1/2,C1)", "=ROUND(D1,2)", "=E1+B1"]]
    for r in range(2, rows + 1):
        lines.append([str(r), f"=A{r}*$Z$1", f"=B{r}+C{r - 1}", f"=IF(C{r}>2,C{r}/2,C{r})", f"=ROUND(D{r},2)", f"=E{r}+B{r}"])
    with serving(tmp / "recalc", state=tmp / "recalc-state") as (bridge, server):
        book = Book(bridge, create=False)
        opened = book.call("open", {"format": "csv", "bytes": b(csv_bytes(lines))})
        if not failures.check("open the recalculation book", opened.ok, opened.describe()):
            return
        times = []
        for i in range(5):
            edit = book.apply([{"ref": "Z1", "input": str(1 + i / 10)}])
            failures.check(f"edit {i} recalculating every formula", edit.ok, edit.describe())
            times.append(edit.ms)
        failures.check(f"full-recalculation edits at maxFormulaCells within {LIMIT_EDIT_CEILING_MS} ms", max(times) <= LIMIT_EDIT_CEILING_MS,
                       times)
        print(f"M12 measure: full-recalculation edit at {L['maxFormulaCells']} formulas: {sorted(times)} ms")
    server = Workerd(tmp / "recalc", tmp / "recalc-state")
    bridge = server.start()
    try:
        first = Book(bridge, book.id, create=False).call("read", {"ref": "A1:F10"})
        failures.check(f"cold open at maxFormulaCells within {LIMIT_COLD_CEILING_MS} ms", first.ok and first.ms <= LIMIT_COLD_CEILING_MS,
                       f"{first.describe()[:200]} in {first.ms} ms")
        print(f"M12 measure: cold open at {L['maxFormulaCells']} formulas after 5 edits: {first.ms} ms")
    finally:
        server.stop()


def legacy(failures, tmp):
    """A workbook over maxCells written by the M10 release (main 2d1c16a) opens under M12 unlocked."""
    old = m10_dist()
    state = tmp / "legacy-state"
    data, rows, width = book_csv(L["maxCells"] + 40, 0)
    workbook = new_workbook()
    server = Workerd(stage(tmp / "legacy-m10", dist=old, host=None), state)
    bridge = server.start()
    try:
        made = Book(bridge, workbook, create=False).call("open", {"format": "csv", "bytes": b(data)})
        failures.check("M10 opens a CSV over maxCells", made.ok, made.describe())
    finally:
        server.stop()
    server = Workerd(hooked(tmp / "legacy-m12"), state)
    bridge = server.start()
    try:
        book = Book(bridge, workbook, create=False)
        book.key = 0
        stats = book.call("stats", {}).value or {}
        failures.expect("the legacy workbook's stats", stats.get("cells"), L["maxCells"] + 40)
        settings = book.call("inspect", {"settings": True})
        failures.expect("the legacy workbook is UTC", (settings.value or {}).get("settings"), {"timeZone": "UTC"})
        head = book.head() or {}
        failures.expect("digest at the legacy head equals head's", (book.call("digest", {"at": head.get("tx", "0")}).value or {}).get("digest"),
                        head.get("digest"))
        failures.check("editing it in place", book.apply([{"ref": "A1", "input": "9"}]).ok)
        refused(failures, "growing it", book.apply([{"ref": f"A{rows + 2}", "input": "1"}]), "maxCells")
        legacy_tx = (book.head() or {}).get("tx")
        failures.check("shrinking it", book.apply([{"ref": "A1", "input": ""}, {"ref": "B1", "input": ""}]).ok)
        refused(failures, "a revertTo back over the limit", book.call("revertTo", {"requestId": book.next_key(), "tx": legacy_tx}),
                "maxCells")
        refused(failures, "forking it", bridge.call("fork", book.ctx(), {"requestId": 1, "target": target_ctx()}), "maxCells")
    finally:
        server.stop()


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        with serving(tmp / "run", state=tmp / "state") as (bridge, server):
            with failures.guard("tabs"):
                sheets(failures, bridge)
            with failures.guard("formula cells"):
                formulas(failures, bridge)
        with failures.guard("populated cells"):
            cells(failures, tmp)
        with failures.guard("recalculation at the limit"):
            recalculation(failures, tmp)
        with failures.guard("an M10 workbook over the limits"):
            legacy(failures, tmp)
    return failures.report("limits")


if __name__ == "__main__":
    sys.exit(main())
