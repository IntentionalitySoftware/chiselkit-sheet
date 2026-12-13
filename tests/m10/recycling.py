"""M10 instance recycling (docs/contracts/m10.md §2, §7): a WebAssembly trap
in one workbook's call, and a Durable Object stub that is overloaded or reset,
answer EngineUnavailable; nothing of that call commits; no later call reaches
a trapped instance; other workbooks answer their committed state; retries
apply exactly once. Runs the unmodified production module behind
tests/m10/trap-entry.mjs."""

import json
import sys
import tempfile
from pathlib import Path

from common import Failures, build, ctx, databases, journal, new_workbook, session, tables


def edits(column, key):
    return [{"ref": f"{column}{key}", "input": str(key)}, {"ref": f"{column}1000", "input": f"=SUM({column}1:{column}999)"}]


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        bridge, server = session(Path(tmp) / "run", trap=True, state=state)
        stats = lambda: bridge.control("stats")["outcome"]
        try:
            books = {"A": new_workbook(), "B": new_workbook()}
            for column, workbook in books.items():
                failures.check(f"create {column}", bridge.call("create", ctx(workbook), {}).ok)
                for key in (1, 2, 3):
                    failures.check(f"{column} write {key}", bridge.call(
                        "apply", ctx(workbook), {"requestId": key, "edits": edits(column, key)}).ok)
            read = lambda column: bridge.call("read", ctx(books[column]), {"ref": f"{column}1:{column}1000"})
            committed = {column: read(column).json for column in books}
            unavailable = 0
            for skip, key in zip(range(0, 6), range(10, 16)):
                before = stats()
                bridge.control("armTrap", skip)
                trapped = bridge.call("apply", ctx(books["A"]), {"requestId": key, "edits": edits("A", key)})
                after = stats()
                if trapped.code == "EngineUnavailable":
                    unavailable += 1
                    failures.check(f"trap at call {skip}: injected", after["injected"] == before["injected"] + 1, after)
                else:
                    failures.check(f"trap at call {skip}: an untrapped call succeeds", trapped.ok, trapped.describe())
                bridge.control("armTrap", -1)
                failures.expect(f"trap at call {skip}: B keeps its committed state", read("B").json, committed["B"])
                retry = bridge.call("apply", ctx(books["A"]), {"requestId": key, "edits": edits("A", key)})
                failures.check(f"trap at call {skip}: A's retry applies", retry.ok, retry.describe())
                if trapped.ok:
                    failures.expect(f"trap at call {skip}: the retry returns the first answer", retry.json, trapped.json)
                current = stats()
                failures.expect(f"trap at call {skip}: no call reached a trapped instance", current["poisonedCalls"], 0)
                if trapped.code == "EngineUnavailable":
                    failures.check(f"trap at call {skip}: a fresh instance replaced the trapped one",
                                   current["instances"] > before["instances"], (before, current))
            failures.check("the injected trap reached an apply at least once", unavailable >= 1, unavailable)
            write = bridge.call("apply", ctx(books["B"]), {"requestId": 4, "edits": edits("B", 4)})
            failures.expect("B commits normally after A's traps", (write.value or {}).get("tx"), "4")

            # A trap in a read, and in a create.
            bridge.control("armTrap", 0)
            failures.expect("a trapped read", bridge.call("read", ctx(books["A"]), {"ref": "A1"}).code, "EngineUnavailable")
            failures.check("the next read answers", bridge.call("read", ctx(books["A"]), {"ref": "A1"}).ok)
            fresh = new_workbook()
            bridge.control("armTrap", 0)
            first = bridge.call("create", ctx(fresh), {})
            bridge.control("armTrap", -1)
            failures.check("a trapped create is EngineUnavailable or done",
                           first.code == "EngineUnavailable" or first.ok, first.describe())
            failures.check("its retry creates", bridge.call("create", ctx(fresh), {}).ok)

            # A trap during destroy: never a half-erased workbook that answers.
            doomed = new_workbook()
            failures.check("create a workbook to destroy", bridge.call("create", ctx(doomed), {}).ok)
            bridge.control("armTrap", 0)
            first = bridge.call("destroy", ctx(doomed), {})
            bridge.control("armTrap", -1)
            failures.check("a trapped destroy is EngineUnavailable or done",
                           first.code == "EngineUnavailable" or first.ok, first.describe())
            failures.check("its retry destroys", bridge.call("destroy", ctx(doomed), {}).ok)
            failures.expect("then it is Deleted", bridge.call("read", ctx(doomed), {"ref": "A1"}).code, "Deleted")

            # Overloaded, lost and reset Durable Object stubs.
            for n, method, payload in ((0, "read", {"ref": "A1"}), (1, "apply", {"requestId": 20, "edits": edits("A", 20)}),
                                       (2, "inspect", {}), (3, "apply", {"requestId": 21, "edits": edits("A", 21)})):
                bridge.control("armOverload", 1)
                result = bridge.call(method, ctx(books["A"]), payload)
                failures.expect(f"stub failure {n} on {method}", result.code, "EngineUnavailable")
                again = bridge.call(method, ctx(books["A"]), payload)
                failures.check(f"stub failure {n}: the retry answers", again.ok, again.describe())
            failures.expect("poisoned calls overall", stats()["poisonedCalls"], 0)
            bridge.observer.merge_into(failures)
        finally:
            server.stop()
        counts = {}
        for path in databases(state):
            if "journal" not in tables(path):
                continue
            for _, delta in journal(path)[1:]:
                for item in json.loads(delta).get("edits", []):
                    ref = item["ref"]
                    if ref[1:] != "1000":
                        counts[ref] = counts.get(ref, 0) + 1
        want = {f"A{k}": 1 for k in (1, 2, 3, *range(10, 16), 20, 21)} | {f"B{k}": 1 for k in (1, 2, 3, 4)}
        failures.expect("every key committed exactly once", counts, want)
    return failures.report("recycling")


if __name__ == "__main__":
    sys.exit(main())
