"""M10 destroy (docs/contracts/m10.md §4, E5 semantics pulled into M10 for
CanvasView's erase): a tombstone first, then every method answers Deleted; a
retried destroy is a no-op success; nothing can recreate the workbook; and
its data is gone from storage, also across cold opens, concurrent retries and
a crash in the middle of a destroy. A destroy whose registry call fails without
the object resetting (CHIS-94 F1: the registry rejects, or commits and the reply
is lost; tests/m10/trap-entry.mjs) leaves nothing served in the same wake: an
apply to the created workbook is not acknowledged and a create of a
never-created one does not succeed."""

import os
import random
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path

from common import (Failures, Observer, Workerd, b, build, contract, ctx, databases, journal, new_workbook, session,
                    stage, tables, HOST)

SEED = int(os.environ.get("M10_SEED", "0") or 0) or random.SystemRandom().randrange(1, 2**62)


def marked(marker, key):
    return {"requestId": key, "edits": [{"ref": f"A{key}", "input": f"{marker}-{key}"},
                                       {"ref": f"B{key}", "input": f'=LEN(A{key})&"{marker}"'}]}


def every_method(bridge, workbook, failures, label, *, code="Deleted"):
    calls = [("create", {}), ("open", {"format": "csv", "bytes": b(b"1\n")}),
             ("open", {"format": "xlsx", "bytes": b(b"PK\x03\x04")}), ("inspect", {}), ("resolve", {"ref": "A1"}),
             ("read", {"ref": "A1:B2"}), ("apply", {"requestId": 1, "edits": [{"ref": "A1", "input": "1"}]}),
             ("apply", {"requestId": 424242, "edits": []}), ("export", {}), ("lastEdited", {"ref": "A1"})]
    for method, payload in calls:
        failures.expect(f"{label}: {method}", bridge.call(method, ctx(workbook), payload).code, code)


def files_containing(state, needle):
    found = []
    for path in sorted(state.rglob("*")):
        if path.is_file() and needle.encode() in path.read_bytes():
            found.append(path.name)
    return found


def main():
    failures = Failures()
    build()
    rng = random.Random(SEED)
    print(f"M10 destroy seed {SEED}")
    with tempfile.TemporaryDirectory() as tmp:
        directory = stage(Path(tmp) / "run", host=HOST)
        state = directory / "state"
        observer = Observer(contract())

        def start():
            server = Workerd(directory, state)
            bridge = server.start()
            bridge.observer = observer
            return bridge, server

        doomed, keeper = new_workbook(), new_workbook()
        gone_marker, kept_marker = "ERASEME" + secrets.token_hex(6), "KEEPME" + secrets.token_hex(6)
        bridge, server = start()
        try:
            for workbook, marker in ((doomed, gone_marker), (keeper, kept_marker)):
                failures.check("create", bridge.call("create", ctx(workbook), {}).ok)
                for key in range(1, 71):
                    result = bridge.call("apply", ctx(workbook), marked(marker, key))
                    if not result.ok:
                        failures.append(f"write {key}: {result.describe()}")
                        break
            kept = bridge.call("read", ctx(keeper), {"ref": "A1:B70", "formulas": True}).json

            # Concurrent destroys racing a write and a read.
            racing = bridge.batch([("destroy", [ctx(doomed), {}])] * 3 + [
                ("apply", [ctx(doomed), marked(gone_marker, 71)]), ("read", [ctx(doomed), {"ref": "A1"}]),
                ("destroy", [ctx(doomed), {}])])
            destroys = [racing[i] for i in (0, 1, 2, 5)]
            failures.check("concurrent destroys succeed", all(r.ok for r in destroys), [r.describe() for r in destroys])
            failures.expect("concurrent destroys answer identical bytes", len({r.json for r in destroys}), 1)
            failures.expect("destroy value", destroys[0].value, {"destroyed": True})
            for r in racing[3:5]:
                failures.check(f"a racing {r.method} either ran before the tombstone or is Deleted",
                               r.ok or r.code == "Deleted", r.describe())
            failures.expect("a retried destroy is a no-op success", bridge.call("destroy", ctx(doomed), {}).json,
                            destroys[0].json)
            every_method(bridge, doomed, failures, "after destroy")
            failures.expect("another tenant's destroy", bridge.call(
                "destroy", ctx(doomed, organization="org_other", canvas="cv_other"), {}).code, "TenantMismatch")
            failures.expect("another tenant's read of the tombstone", bridge.call(
                "read", ctx(doomed, organization="org_other", canvas="cv_other"), {"ref": "A1"}).code, "TenantMismatch")
            failures.expect("a viewer's destroy", bridge.call("destroy", ctx(keeper, role="viewer"), {}).code,
                            "RoleForbidden")
            failures.expect("the other workbook is untouched",
                            bridge.call("read", ctx(keeper), {"ref": "A1:B70", "formulas": True}).json, kept)

            # A workbook never created (create lost or still in flight) is tombstoned too.
            never = new_workbook()
            failures.check("destroy of a never-created workbook", bridge.call("destroy", ctx(never), {}).ok)
            every_method(bridge, never, failures, "never created, destroyed")
        finally:
            server.stop()

        failures.expect("the destroyed workbook's data is gone from every stored file", files_containing(state, gone_marker), [])
        failures.check("control: the kept workbook's data is found by the same scan", files_containing(state, kept_marker))
        for path in databases(state):
            contents = tables(path)
            if kept_marker.encode() in path.read_bytes():
                continue
            leftovers = {name: len(rows) for name, rows in contents.items()
                         if rows and name in ("journal", "receipts", "receipt_parts", "snapshots", "snapshot_parts",
                                              "identity", "base", "base_parts", "migrations", "actors")}
            failures.expect(f"no workbook rows left in {path.name[:12]}", leftovers, {})

        bridge, server = start()
        try:
            every_method(bridge, doomed, failures, "after a cold open")
            failures.expect("a retried destroy after a cold open", bridge.call("destroy", ctx(doomed), {}).ok, True)
            failures.expect("the kept workbook after a cold open",
                            bridge.call("read", ctx(keeper), {"ref": "A1:B70", "formulas": True}).json, kept)
        finally:
            server.stop()

        # A crash in the middle of a destroy never leaves a workbook that can be recreated empty.
        victims = []
        for round_ in range(5):
            bridge, server = start()
            victim, marker = new_workbook(), "CRASH" + secrets.token_hex(6)
            failures.check("create", bridge.call("create", ctx(victim), {}).ok)
            for key in range(1, 66 + round_):
                bridge.call("apply", ctx(victim), marked(marker, key))
            thread = threading.Thread(target=lambda: _quiet(bridge.call, "destroy", ctx(victim), {}))
            thread.start()
            time.sleep(rng.uniform(0.0, 0.04))
            server.kill()
            thread.join(timeout=60)
            bridge, server = start()
            try:
                # The kill may land before the destroy did anything: then the workbook is intact and the
                # create is an identical retry of the original (§4). It must never be a new, empty one.
                again = bridge.call("create", ctx(victim), {})
                intact = bridge.call("read", ctx(victim), {"ref": "A1"})
                failures.check(f"crash {round_}: after a crashed destroy the workbook is intact or Deleted",
                               again.code == "Deleted" or (intact.ok and intact.value.get("values") == [[["text", f"{marker}-1"]]]),
                               (again.describe(), intact.describe()))
                retry = bridge.call("destroy", ctx(victim), {})
                failures.check(f"crash {round_}: the destroy retry succeeds", retry.ok, retry.describe())
                every_method(bridge, victim, failures, f"crash {round_}: after the retry")
            finally:
                server.stop()
            victims.append(marker)
        for marker in victims:
            failures.expect(f"crashed destroy {marker}: data gone", files_containing(state, marker), [])
        observer.merge_into(failures)
        registry_failures(Path(tmp), failures)
    return failures.report("destroy")


def registry_failures(tmp, failures):
    """CHIS-94 F1: the registry call of a destroy fails and the object is not reset, so the
    same wake goes on serving. A crash resets the object; this does not."""
    bridge, server = session(tmp / "registry", trap=True, state=tmp / "registry-state")
    injected = lambda: bridge.control("stats")["outcome"].get("registryFailures", 0)
    try:
        for mode in ("refused", "lost"):
            workbook, marker = new_workbook(), "F1" + mode.upper()
            failures.check(f"F1 {mode}: create", bridge.call("create", ctx(workbook), {}).ok)
            failures.check(f"F1 {mode}: write", bridge.call("apply", ctx(workbook), marked(marker, 1)).ok)
            before = injected()
            failures.check(f"F1 {mode}: arm", bridge.control("armRegistry", mode)["outcome"])
            destroyed = bridge.call("destroy", ctx(workbook), {})
            failures.expect(f"F1 {mode}: the registry failure was injected into the destroy", injected() - before, 1)
            after = bridge.call("apply", ctx(workbook), marked(marker, 2))
            failures.check(f"F1 {mode}: an apply in the same wake after the failed destroy is not acknowledged",
                           not after.ok, (destroyed.describe(), after.describe()))
            retry = bridge.call("destroy", ctx(workbook), {})
            failures.check(f"F1 {mode}: the destroy retry succeeds", retry.ok, retry.describe())
            every_method(bridge, workbook, failures, f"F1 {mode}: after the retry")
        never = new_workbook()
        before = injected()
        failures.check("F1 never created: arm", bridge.control("armRegistry", "lost")["outcome"])
        destroyed = bridge.call("destroy", ctx(never), {})
        failures.expect("F1 never created: the lost registry reply was injected", injected() - before, 1)
        created = bridge.call("create", ctx(never), {})
        failures.check("F1 never created: a create in the same wake after the destroy's registry reply was lost "
                       "does not succeed", not created.ok, (destroyed.describe(), created.describe()))
        retry = bridge.call("destroy", ctx(never), {})
        failures.check("F1 never created: the destroy retry succeeds", retry.ok, retry.describe())
        every_method(bridge, never, failures, "F1 never created: after the retry")
    finally:
        server.stop()


def _quiet(function, *args):
    try:
        return function(*args)
    except Exception as error:  # noqa: BLE001 (the process was killed under the call)
        return error


if __name__ == "__main__":
    sys.exit(main())
