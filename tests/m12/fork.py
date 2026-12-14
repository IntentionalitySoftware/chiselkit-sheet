"""M12 fork step (docs/contracts/m12.md §2): a fork copies the source's tabs, names, inputs, formats and
time zone at a tx into a new workbook pinned to a new tenant, as its tx 0; values, displays and
spills equal the source's at that tx; history stays behind; the source is untouched; tenancy, roles
and refusals; exactly once (retries, concurrent copies, kills); and the copy is independent."""

import sys
import tempfile
import time
from pathlib import Path

from harness import (Book, Failures, Result, Workerd, build, details, hooked, populated_counts, serving, short,
                     target_ctx)

SETUP = [
    {"op": "renameSheet", "sheet": "Sheet1", "name": "Summary"},
    {"op": "addSheet", "name": "Data", "id": 7},
    {"op": "addSheet", "name": "Old", "id": 9},
    {"op": "defineName", "name": "Rate", "scope": None, "definition": "=Data!$B$1"},
    {"op": "defineName", "name": "Local", "scope": "Data", "definition": "=Data!$A$1:$A$5"},
    {"ref": "Data!A1", "input": "10"}, {"ref": "Data!A2", "input": "20"}, {"ref": "Data!A3", "input": "30"},
    {"ref": "Data!A4", "input": "40.5"}, {"ref": "Data!A5", "input": "Widget"},
    {"ref": "Data!B1", "input": "8%"}, {"ref": "Data!C1", "input": "=SEQUENCE(3,2,1,1)"},
    {"ref": "Summary!A1", "input": "=SUM(Data!A1:A4)*(1+Rate)"}, {"ref": "Summary!A2", "input": "=Old!A1*2"},
    {"ref": "Old!A1", "input": "5"}, {"ref": "Summary!A3", "input": "=COUNTA(Data!A:A)"},
    {"ref": "Summary!A4", "input": "=TEXT(Summary!A1,\"0.00\")"},
    {"op": "setFormat", "ref": "Summary!A1:A2", "format": "#,##0.00"},
    {"op": "setFormat", "ref": "Data!E5", "format": "0.0%"},
]
LATER = [
    [{"ref": "Data!A1", "input": "11"}, {"op": "insertRows", "ref": "Data!1:1"}],
    [{"op": "deleteSheet", "sheet": "Old"}, {"ref": "Summary!B1", "input": "=Rate*100"}],
]


def same_grid(failures, label, got, want):
    if isinstance(got, str) or isinstance(want, str):
        failures.append(f"{label}: {got if isinstance(got, str) else want}")
        return False
    if got != want:
        failures.append(f"{label}: {got.diff(want)}")
        return False
    return True


def settings(book, at=None):
    payload = {"settings": True} if at is None else {"settings": True, "at": at}
    result = book.call("inspect", payload)
    return {k: result.value.get(k) for k in ("sheets", "names", "settings")} if result.ok else result.describe()


def fork(bridge, source, target, requestId=1, **extra):
    return bridge.call("fork", source.ctx(), {"requestId": requestId, "target": target, **extra})


def as_book(bridge, target):
    book = Book(bridge, target["workbook"], organization=target["organization"], canvas=target["canvas"], create=False)
    return book


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory, state = Path(tmp) / "run", Path(tmp) / "state"
        with serving(directory, state=state) as (bridge, server), failures.guard("fork"):
            source = Book(bridge, timeZone="America/Chicago")
            if True:
                done = source.apply(SETUP)
                if not failures.check("setup", done.ok, done.describe()):
                    return failures.report("fork")
                for edits in LATER:
                    failures.check("later write", source.apply(edits).ok)
                grids = {tx: source.grid(at=tx) for tx in ("1", "2", "3")}
                inspected = {tx: settings(source, at=tx) for tx in ("1", "2", "3")}
                digests = {tx: (source.call("digest", {"at": tx}).value or {}).get("digest") for tx in ("1", "2", "3")}
                head_before = source.head()

                # Fork at the head and at a past tx, across organizations.
                for at, tx in ((None, "3"), ("1", "1"), ("2", "2")):
                    target = target_ctx()
                    result = fork(bridge, source, target, requestId=10 + int(tx), **({} if at is None else {"at": at}))
                    if not failures.check(f"fork at {at or 'head'}", result.ok, result.describe()):
                        continue
                    failures.expect(f"fork at {at or 'head'}: value", result.value,
                                    {"tx": "0", "engine": result.value.get("engine"), "sourceTx": tx})
                    copy = as_book(bridge, target)
                    same_grid(failures, f"fork at {at or 'head'}: the target's grid equals the source's at {tx}",
                              copy.grid(), grids[tx])
                    failures.expect(f"fork at {at or 'head'}: tabs, names and time zone", settings(copy), inspected[tx])
                    head = copy.head() or {}
                    failures.expect(f"fork at {at or 'head'}: target head tx", head.get("tx"), "0")
                    failures.expect(f"fork at {at or 'head'}: target digest equals the source's digest at {tx}",
                                    head.get("digest"), digests[tx])
                    since = copy.call("changesSince", {"tx": "0"})
                    failures.expect(f"fork at {at or 'head'}: no change data at tx 0", since.value,
                                    {"tx": "0", "changes": []})
                    edited = copy.call("lastEdited", {"ref": "Data!A1:A6"})
                    cells = [c for row in (edited.value or {}).get("cells", []) for c in row if c is not None]
                    failures.check(f"fork at {at or 'head'}: lastEdited is the load by the target's actor",
                                   cells and all(c.get("tx") == "0" and c.get("actor") == target["actor"] for c in cells),
                                   short(edited.outcome))
                    past = copy.call("read", {"ref": "Data!A1", "at": "1"})
                    failures.expect(f"fork at {at or 'head'}: the target has no history past its tx 0", past.code,
                                    "InvalidRequest")
                    stats = copy.call("stats", {})
                    grid = copy.grid()
                    if stats.ok and not isinstance(grid, str):
                        cells_n, formulas_n = populated_counts(grid)
                        failures.expect(f"fork at {at or 'head'}: stats counts", {k: stats.value.get(k) for k in ("cells", "formulaCells")},
                                        {"cells": cells_n, "formulaCells": formulas_n})
                    if tx == "3":
                        added = copy.apply([{"op": "addSheet", "name": "Next"}])
                        sheets = ((added.value or {}).get("changes") or {}).get("sheets") or []
                        failures.check("the target's next tab ID is one more than the largest it was forked with",
                                       [8, "Next"] in [list(s) for s in sheets], short(sheets))
                        failures.check("the copy is independent: a target write leaves the source",
                                       source.head() == head_before)
                        failures.check("source write", source.apply([{"ref": "Data!A2", "input": "999"}]).ok)
                        moved = copy.grid()
                        failures.check("the copy is independent: a source write leaves the target",
                                       not isinstance(moved, str) and moved.cells.get((7, 2, 1)) != ((source.grid().cells or {}).get((7, 2, 1))))
                failures.expect("the source keeps its head (forks make no source transaction)",
                                {k: (source.head() or {}).get(k) for k in ("tx",)}, {"tx": "4"})

                with failures.guard("exactly once"):
                    exactly_once(failures, bridge, source)
                with failures.guard("refusals"):
                    refusals(failures, bridge, source)
                with failures.guard("crossing forks"):
                    crossing(failures, bridge)
        with failures.guard("kills mid-fork"):
            crashes(failures, Path(tmp))
    return failures.report("fork")


def exactly_once(failures, bridge, source):
    target = target_ctx()
    first = fork(bridge, source, target, requestId=40)
    if not failures.check("fork for retries", first.ok, first.describe()):
        return
    source.apply([{"ref": "Data!A3", "input": "31"}])
    again = fork(bridge, source, {**target, "issuedAt": {"$now": 0}}, requestId=40)
    failures.expect("an identical retry after the source moved returns the original bytes", again.json, first.json)
    failures.expect("a retry with another requestId", fork(bridge, source, target, requestId=41).code, "WorkbookExists")
    failures.expect("a retry with another at", fork(bridge, source, target, requestId=40, at="1").code, "WorkbookExists")
    failures.expect("a create on the fork target", bridge.call("create", target, {}).code, "WorkbookExists")
    other = target_ctx()
    copies = bridge.batch([("fork", [source.ctx(), {"requestId": 50, "target": other}])] * 3)
    failures.check("concurrent identical forks all succeed", all(c.ok for c in copies), [c.describe() for c in copies])
    failures.check("with identical bytes", len({c.json for c in copies}) == 1)
    copy = as_book(bridge, other)
    failures.expect("one target at tx 0", (copy.head() or {}).get("tx"), "0")
    doomed = Book(bridge)
    doomed.apply([{"ref": "A1", "input": "3"}])
    kept = target_ctx()
    original = fork(bridge, doomed, kept, requestId=55)
    if failures.check("fork before its source is destroyed", original.ok, original.describe()):
        doomed.call("destroy", {})
        late = fork(bridge, doomed, {**kept, "issuedAt": {"$now": 0}}, requestId=55)
        failures.expect("an identical retry after the source was destroyed returns the original bytes", late.json, original.json)
        failures.expect("the copy outlives its destroyed source", (as_book(bridge, kept).head() or {}).get("tx"), "0")


def crossing(failures, bridge):
    """Forks crossing between two workbooks at once (A to B and B to A) all settle within a minute."""
    a, b = Book(bridge, organization="org_beta", canvas="cv_beta"), Book(bridge, organization="org_beta", canvas="cv_beta")
    a.apply([{"ref": "A1", "input": "1"}])
    b.apply([{"ref": "A1", "input": "2"}])
    fresh = target_ctx()
    cases = (("between two existing workbooks", [(a, b.ctx()), (b, a.ctx())], [{"WorkbookExists"}, {"WorkbookExists"}]),
             ("into a new workbook and out of it", [(a, fresh), (Book(bridge, fresh["workbook"], organization="org_beta",
                                                                      canvas="cv_beta", create=False), a.ctx())],
              [{"ok"}, {"WorkbookExists", "WorkbookNotFound"}]))
    for label, pairs, want in cases:
        calls = [{"method": "fork", "args": [src.ctx(), {"requestId": 90 + i, "target": tgt}]} for i, (src, tgt) in enumerate(pairs)]
        started = time.monotonic()
        try:
            raws = bridge.post({"op": "batch", "calls": calls}, timeout=60)
        except Exception as error:  # noqa: BLE001 (a hang is the failure)
            failures.check(f"crossing forks {label} settle within 60 s", False, f"{type(error).__name__}: {error}"[:300])
            continue
        failures.check(f"crossing forks {label} settle within 60 s", time.monotonic() - started < 60)
        codes = [(lambda r: "ok" if r.ok else r.code or r.describe())(Result("fork", raw)) for raw in raws]
        failures.check(f"crossing forks {label}: outcomes", all(c in w for c, w in zip(codes, want)), codes)


def refusals(failures, bridge, source):
    def code(label, result, want, reason=None):
        failures.expect(label, result.code, want)
        if reason and result.code == want:
            failures.expect(f"{label}: details", {k: (details(result) or {}).get(k) for k in reason}, reason)

    target = target_ctx()
    code("a viewer forks", bridge.call("fork", source.ctx(role="viewer"), {"requestId": 60, "target": target}), "RoleForbidden")
    code("a viewer target", fork(bridge, source, target_ctx(role="viewer"), 61), "RoleForbidden")
    code("another tenant forks the source", bridge.call("fork", source.ctx(organization="org_mallory"),
                                                        {"requestId": 62, "target": target}), "TenantMismatch")
    code("a stale target context", fork(bridge, source, target_ctx(offset=-31000), 63), "InvalidContext",
         {"reason": "stale", "field": "target"})
    code("a malformed target context", fork(bridge, source, {**target_ctx(), "version": 2}, 64), "InvalidContext",
         {"field": "target"})
    code("the source as its own target", fork(bridge, source, {**target_ctx(), "workbook": source.id,
                                                              "organization": source.organization, "canvas": source.canvas}, 65),
         "InvalidRequest")
    code("at past the head", fork(bridge, source, target_ctx(), 66, at="999"), "InvalidRequest")
    code("a requestId of 0", fork(bridge, source, target_ctx(), 0), "InvalidRequest")
    code("an unknown input field", bridge.call("fork", source.ctx(), {"requestId": 67, "target": target_ctx(), "mode": "x"}),
         "InvalidRequest")
    unknown = Book(bridge, create=False)
    code("an unknown source", fork(bridge, unknown, target_ctx(), 68), "WorkbookNotFound")
    taken = Book(bridge, organization="org_gamma", canvas="cv_gamma")
    code("a target pinned to another tenant", fork(bridge, source, {**target_ctx(), "workbook": taken.id}, 69), "TenantMismatch")
    same_tenant = Book(bridge, organization="org_beta", canvas="cv_beta")
    code("a target that exists", fork(bridge, source, {**target_ctx(), "workbook": same_tenant.id}, 70), "WorkbookExists")
    gone = Book(bridge, organization="org_beta", canvas="cv_beta")
    gone.call("destroy", {})
    code("a destroyed target", fork(bridge, source, {**target_ctx(), "workbook": gone.id}, 71), "Deleted")
    for label, tgt in (("refused forks leave their target uncreated", target),):
        failures.expect(label, bridge.call("inspect", tgt, {}).code, "WorkbookNotFound")
    dead = Book(bridge)
    dead.apply([{"ref": "A1", "input": "1"}])
    dead.call("destroy", {})
    code("a destroyed source", fork(bridge, dead, target_ctx(), 72), "Deleted")


def crashes(failures, tmp):
    """Kill workerd while forks are in flight: each target is absent or complete, and a retry
    completes it with the source's grid."""
    directory, state = tmp / "crash", tmp / "crash-state"
    hooked(directory)
    server = Workerd(directory, state)
    bridge = server.start()
    source = Book(bridge)
    rows = [{"ref": f"A{r}", "input": str(r)} for r in range(1, 401)] + \
           [{"ref": f"B{r}", "input": f"=A{r}*2+SUM($A$1:A{r})"} for r in range(1, 401)]
    source.chunks(rows, 400)
    want = source.grid()
    targets = []
    for delay in (0.0, 0.02, 0.05, 0.1, 0.2, 0.4):
        target = target_ctx()
        targets.append(target)
        bridge.detach("fork", [source.ctx(), {"requestId": 100 + len(targets), "target": target}])
        time.sleep(delay)
        server.kill()
        server = Workerd(directory, state)
        bridge = server.start()
        copy = as_book(bridge, target)
        seen = copy.call("inspect", {})
        if seen.ok:
            same_grid(failures, f"kill {delay}s into a fork: a target that exists is complete", copy.grid(), want)
        else:
            failures.expect(f"kill {delay}s into a fork: an absent target", seen.code, "WorkbookNotFound")
        retry = bridge.call("fork", source.ctx(), {"requestId": 100 + len(targets), "target": {**target, "issuedAt": {"$now": 0}}})
        failures.check(f"kill {delay}s into a fork: the retry completes it", retry.ok, retry.describe())
        same_grid(failures, f"kill {delay}s into a fork: after the retry", copy.grid(), want)
    server.kill()
    server = Workerd(directory, state)
    bridge = server.start()
    try:
        for target in targets:
            same_grid(failures, "every fork target survives a restart", as_book(bridge, target).grid(), want)
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
