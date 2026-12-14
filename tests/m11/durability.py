"""M11 durability step (docs/contracts/m11.md §7, m10 §3, §5, §6): the new writes are exactly-once
(identical retries, concurrent copies, RequestMismatch, a kill after the reply, a lost reply),
journaled in contiguous rows (cell-only rows stay M8 deltas), rebuilt by cold opens with and
without snapshots, tenant- and role-checked, and refused with Deleted after destroy, leaving no byte."""

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from harness import (SEED, Failures, Workerd, build, ctx, databases, edit, journal, new_workbook, read_grid,
                     session, tables)
from mirror import Generator, Mirror, entry

MARKER = "Zq7Marker"


def call(bridge, workbook, method, payload, **kw):
    return bridge.call(method, ctx(workbook, **kw), payload)


def picture(bridge, workbook):
    grid = read_grid(bridge, ctx(workbook))
    head = call(bridge, workbook, "head", {})
    return grid, head.outcome


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory, state = Path(tmp) / "run", Path(tmp) / "state"
        bridge, server = session(directory, state=state)
        workbook = new_workbook()
        try:
            failures.check("create", call(bridge, workbook, "create", {}).ok)
            structural = {"requestId": 1, "edits": [{"op": "insertRows", "ref": "1:2"}, {"ref": "A1", "input": "7"},
                                                    {"op": "addSheet", "name": MARKER},
                                                    {"op": "defineName", "name": "nm_mark", "scope": None,
                                                     "definition": f"='{MARKER}'!$A$1"}]}
            copies = bridge.batch([("apply", [ctx(workbook), structural])] * 3)
            failures.check("concurrent copies of a structural write all succeed", all(c.ok for c in copies),
                           [c.describe() for c in copies])
            failures.check("with byte-identical values", len({c.json for c in copies}) == 1)
            first = copies[0]
            again = call(bridge, workbook, "apply", structural)
            failures.expect("a retry answers identical bytes", again.json, first.json)
            failures.expect("one transaction", (call(bridge, workbook, "head", {}).value or {}).get("tx"), "1")
            failures.expect("same key, other edits", call(bridge, workbook, "apply", {**structural, "edits": structural["edits"][:1]}).code,
                            "RequestMismatch")
            failures.expect("same key, same edits, a baseTx", call(bridge, workbook, "apply", {**structural, "baseTx": "0"}).code,
                            "RequestMismatch")
            reverted = call(bridge, workbook, "revertTo", {"requestId": 2, "tx": "0"})
            failures.check("revertTo", reverted.ok, reverted.describe())
            failures.expect("a revertTo retry answers identical bytes",
                            call(bridge, workbook, "revertTo", {"requestId": 2, "tx": "0"}).json, reverted.json)
            failures.expect("an apply reusing a revertTo key", call(bridge, workbook, "apply", {"requestId": 2, "edits": []}).code,
                            "RequestMismatch")
            failures.expect("a viewer's revertTo", call(bridge, workbook, "revertTo", {"requestId": 3, "tx": "0"}, role="viewer").code,
                            "RoleForbidden")
            failures.expect("a viewer's retry of a committed revertTo",
                            call(bridge, workbook, "revertTo", {"requestId": 2, "tx": "0"}, role="viewer").code, "RoleForbidden")
            for method, payload in (("changesSince", {"tx": "0"}), ("head", {}), ("describe", {}),
                                    ("traceCell", {"ref": "A1"}), ("verifyIntegrity", {})):
                failures.check(f"a viewer may call {method}", call(bridge, workbook, method, payload, role="viewer").ok)
                failures.expect(f"{method} for another tenant",
                                call(bridge, workbook, method, payload, organization="org_other").code, "TenantMismatch")
                failures.expect(f"{method} on an unknown workbook", call(bridge, new_workbook(), method, payload).code,
                                "WorkbookNotFound")
                failures.expect(f"{method} with an unknown field", call(bridge, workbook, method, {**payload, "extra": 1}).code,
                                "InvalidRequest")
            failures.expect("revertTo on an unknown workbook",
                            call(bridge, new_workbook(), "revertTo", {"requestId": 1, "tx": "0"}).code, "WorkbookNotFound")
            for bad in ({"requestId": 9, "tx": 0}, {"requestId": 9, "tx": "01"}, {"requestId": 9}, {"tx": "0"},
                        {"requestId": 0, "tx": "0"}, {"requestId": 9, "tx": "0", "baseTx": 1}):
                failures.expect(f"revertTo {bad}", call(bridge, workbook, "revertTo", bad).code, "InvalidRequest")
            for bad in ({"tx": 0}, {"tx": "-1"}, {}, {"tx": "1.0"}):
                failures.expect(f"changesSince {bad}", call(bridge, workbook, "changesSince", bad).code, "InvalidRequest")

            # A seeded session of 80 writes crossing snapshots, then a kill right after a reply.
            mirror = Mirror()
            try:
                generator = Generator(SEED + 300, mirror)
                key = 10
                for step in range(80):
                    key += 1
                    last_edits = [entry(op) for op in generator.batch()]
                    result = call(bridge, workbook, "apply", {"requestId": key, "edits": last_edits})
                    if not result.ok:
                        failures.append(f"seeded write {step}: {result.describe()}")
                        break
            finally:
                mirror.close()
            last = result
            live = picture(bridge, workbook)
        finally:
            server.kill()

        # Kill after the reply: the write is durable and its retry answers the same bytes.
        server = Workerd(directory, state)
        bridge = server.start()
        try:
            failures.check("a kill after the reply keeps the write", picture(bridge, workbook) == live)
            failures.expect("the last write's retry after the kill answers its original bytes",
                            call(bridge, workbook, "apply", {"requestId": key, "edits": last_edits}).json, last.json)
            # A lost reply: the caller detaches, the process dies, the caller retries under the same key.
            # (revertTo tx 0 above removed the marker tab, so it is added back first.)
            marked = call(bridge, workbook, "apply", {"requestId": 899, "edits": [{"op": "addSheet", "name": MARKER}]})
            failures.check("the marker tab is added back", marked.ok, marked.describe())
            lost = {"requestId": 900, "edits": [{"op": "insertRows", "ref": f"'{MARKER}'!1:1"},
                                                {"ref": f"'{MARKER}'!A1", "input": "once"}]}
            bridge.detach("apply", [ctx(workbook), lost])
            time.sleep(0.3)
            server.kill()
            server = Workerd(directory, state)
            bridge = server.start()
            retry = call(bridge, workbook, "apply", lost)
            failures.check("the retry of a lost reply succeeds", retry.ok, retry.describe())
            column = (call(bridge, workbook, "read", {"ref": f"'{MARKER}'!A1:A3"}).value or {}).get("values") or [[None], [None]]
            failures.expect("and the structural write applied exactly once", column[0][0], ["text", "once"])
            failures.check("not twice", column[1][0] != ["text", "once"], column)
            live = picture(bridge, workbook)
        finally:
            server.stop()

        found = [p for p in databases(state) if "journal" in tables(p)]
        if not failures.check("one workbook database holds a journal", len(found) == 1, [p.name for p in found]):
            return failures.report("durability")
        (db,) = found
        rows = journal(db)
        head_tx = ((live[1] or {}).get("value") or {}).get("tx")
        if not failures.check("head after the session", isinstance(head_tx, str) and head_tx.isdigit(), live[1]):
            head_tx = str(len(rows) - 1)
        head = int(head_tx)
        failures.expect("journal rows are contiguous and never pruned", [s for s, _ in rows], list(range(1, head + 2)))
        for seq, delta in rows[1:]:
            parsed = json.loads(delta)
            cell_only = all(set(e) == {"ref", "input"} for e in parsed.get("edits", [{}])) and "baseTx" not in parsed
            if cell_only and parsed.get("version") == 1:
                if set(parsed) != {"version", "base_id", "tx_id", "clock_ms", "seed", "edits"}:
                    failures.append(f"journal row {seq}: a cell-only row is not the exact M8 delta: {delta[:200]}")
                    break
            elif not (isinstance(parsed.get("version"), int) and parsed["version"] > 1):
                failures.append(f"journal row {seq}: a structural row has version {parsed.get('version')!r}")
                break
        failures.check("snapshots exist after 80 writes", tables(db).get("snapshots"))

        # The snapshot is used, not silently replaced by a full replay: a pre-snapshot row that no
        # replay can apply (an unknown version) is never read, and with the snapshot dropped it is.
        newest = max((row[0] for row in tables(db).get("snapshots") or []), default=0)
        early = [seq for seq, _ in rows[1:] if seq <= newest]
        if failures.check("a journal row precedes the newest snapshot", early, newest):
            def unreadable(conn):
                conn.execute("UPDATE journal SET delta = ? WHERE seq = ?", (json.dumps({"version": 999}), early[-1]))

            def unreadable_without_snapshot(conn):
                unreadable(conn)
                conn.execute("DELETE FROM snapshot_parts")
                conn.execute("DELETE FROM snapshots")
            for name, change, used in (("unreadable", unreadable, True), ("unreadable-unsnapshotted", unreadable_without_snapshot, False)):
                copy = Path(tmp) / name
                shutil.copytree(state, copy)
                (copied,) = [p for p in databases(copy) if "journal" in tables(p)]
                edit(copied, change)
                server = Workerd(directory, copy)
                bridge = server.start()
                try:
                    same = picture(bridge, workbook) == live
                finally:
                    server.stop()
                failures.check("a cold open restores the snapshot without reading earlier rows" if used else
                               "control: without the snapshot, the unreadable row is read", same == used)

        # Cold open from the snapshots, then with every snapshot dropped (full replay).
        for label in ("cold open from a snapshot", "cold open replaying the whole journal"):
            server = Workerd(directory, state)
            bridge = server.start()
            try:
                failures.check(f"{label}: same grid, tabs, names and digest", picture(bridge, workbook) == live)
            finally:
                server.stop()
            edit(db, lambda conn: (conn.execute("DELETE FROM snapshot_parts"), conn.execute("DELETE FROM snapshots")))

        # Destroy: every M11 method answers Deleted, and no byte of the workbook remains.
        server = Workerd(directory, state)
        bridge = server.start()
        try:
            failures.check("destroy", call(bridge, workbook, "destroy", {}).ok)
            for method, payload in (("apply", {"requestId": 5000, "edits": [{"op": "addSheet", "name": "Back"}]}),
                                    ("apply", {"requestId": 1, "edits": structural["edits"]}),
                                    ("revertTo", {"requestId": 5001, "tx": "0"}), ("revertTo", {"requestId": 2, "tx": "0"}),
                                    ("changesSince", {"tx": "0"}), ("head", {}), ("describe", {}),
                                    ("traceCell", {"ref": "A1"}), ("verifyIntegrity", {}), ("read", {"ref": "A1", "at": "1"})):
                failures.expect(f"{method} after destroy", call(bridge, workbook, method, payload).code, "Deleted")
        finally:
            server.stop()
        leftovers = [p.name for p in state.rglob("*") if p.is_file() and MARKER.encode() in p.read_bytes()]
        failures.expect("no stored byte names the destroyed workbook's tab", leftovers, [])
    return failures.report("durability")


if __name__ == "__main__":
    sys.exit(main())
