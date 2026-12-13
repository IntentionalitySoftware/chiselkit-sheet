"""M10 E3: tenant isolation and the caller context (docs/contracts/m10.md §3).
Cross-tenant calls on every method, a forged workbook id, malformed and
unknown ids, stale and future issuedAt, viewer writes, and that no refused
call stores anything."""

import sys
import tempfile
from pathlib import Path

from common import METHODS, WRITES, Failures, b, build, ctx, databases, journal, new_workbook, populated, session
import json

ORG, CANVAS = "org_pinned_7f3a", "cv_pinned_91c2"
OTHER_ORG, OTHER_CANVAS = "org_intruder_55d0", "cv_intruder_0b4e"


def inputs(n):
    """One valid input per method; apply uses request id n."""
    return {"create": {}, "open": {"format": "csv", "bytes": b(b"1,2\n")}, "inspect": {}, "resolve": {"ref": "A1"},
            "read": {"ref": "A1:B2"}, "apply": {"requestId": n, "edits": [{"ref": "A1", "input": str(n)}]},
            "export": {}, "lastEdited": {"ref": "A1:B2"}, "destroy": {}}


def head(bridge, workbook):
    result = bridge.call("read", ctx(workbook, organization=ORG, canvas=CANVAS), {"ref": "A1"})
    return result.value.get("tx") if result.ok else result.describe()


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        bridge, server = session(Path(tmp) / "run", state=state)
        created = []
        try:
            pinned = new_workbook()
            mine = lambda **kw: ctx(pinned, organization=ORG, canvas=CANVAS, **kw)
            failures.check("create", bridge.call("create", mine(), {}).ok)
            created.append(pinned)
            failures.check("first write", bridge.call("apply", mine(), inputs(1)["apply"]).ok)
            start = head(bridge, pinned)

            # Another organization or canvas: every method, writes and keyed retries included.
            for organization, canvas in ((OTHER_ORG, CANVAS), (ORG, OTHER_CANVAS), (OTHER_ORG, OTHER_CANVAS)):
                for i, method in enumerate(METHODS):
                    payload = inputs(1 if method == "apply" else 50 + i)[method]
                    result = bridge.call(method, ctx(pinned, organization=organization, canvas=canvas), payload)
                    failures.expect(f"{method} from {organization}/{canvas}", result.code, "TenantMismatch")
                    leaked = json.dumps(result.outcome)
                    failures.check(f"{method} TenantMismatch leaks the pinned tenant",
                                   ORG not in leaked and CANVAS not in leaked, leaked)
            failures.expect("cross-tenant calls changed nothing", head(bridge, pinned), start)

            # A forged id: tenant B names tenant A's workbook, and A names B's.
            theirs = new_workbook()
            failures.check("second tenant creates", bridge.call(
                "create", ctx(theirs, organization=OTHER_ORG, canvas=OTHER_CANVAS), {}).ok)
            created.append(theirs)
            for method in METHODS:
                result = bridge.call(method, ctx(theirs, organization=ORG, canvas=CANVAS), inputs(7)[method])
                failures.expect(f"forged workbook id: {method}", result.code, "TenantMismatch")
            mine_read = bridge.call("read", ctx(theirs, organization=OTHER_ORG, canvas=OTHER_CANVAS), {"ref": "A1"})
            failures.check("the forged writes did not land",
                           mine_read.ok and mine_read.value.get("tx") == "0", mine_read.describe())

            # Malformed workbook ids never reach storage.
            for bad in ("wb_" + "0" * 31, "wb_" + "0" * 33, "wb_" + "A" * 32, "WB_" + "0" * 32, "wb_../../" + "0" * 23,
                        "wb_" + "0" * 32 + "\n", "", "wb_" + "g" * 32, pinned + " "):
                for method in METHODS:
                    result = bridge.call(method, ctx(bad, organization=ORG, canvas=CANVAS), inputs(8)[method])
                    failures.expect(f"workbook id {bad!r}: {method}", result.code, "InvalidContext")

            # Unknown, well-formed ids.
            unknown = new_workbook()
            for method in METHODS:
                if method in ("create", "open", "destroy"):
                    continue
                result = bridge.call(method, ctx(unknown, organization=ORG, canvas=CANVAS), inputs(9)[method])
                failures.expect(f"unknown workbook: {method}", result.code, "WorkbookNotFound")

            # Freshness, against the engine's clock.
            for offset, reason in ((-31_000, "stale"), (-120_000, "stale"), (6_000, "future"), (60_000, "future")):
                for method in METHODS:
                    result = bridge.call(method, mine(offset=offset), inputs(10)[method])
                    failures.expect(f"issuedAt {offset:+} ms: {method}", result.code, "InvalidContext")
                    failures.expect(f"issuedAt {offset:+} ms: {method} reason",
                                    (result.outcome or {}).get("details", {}).get("reason"), reason)
            for offset in (-25_000, 3_000):
                for method in ("read", "inspect"):
                    result = bridge.call(method, mine(offset=offset), inputs(11)[method])
                    failures.check(f"issuedAt {offset:+} ms is fresh: {method}", result.ok, result.describe())
            failures.expect("fresh write inside the window",
                            bridge.call("apply", mine(offset=-25_000), inputs(2)["apply"]).ok, True)

            # Context shapes.
            base = mine()
            shapes = {
                "version 2": {**base, "version": 2}, "version '1'": {**base, "version": "1"},
                "extra key": {**base, "admin": True}, "missing role": {k: v for k, v in base.items() if k != "role"},
                "role owner": {**base, "role": "owner"}, "actor kind bot": {**base, "actor": {**base["actor"], "kind": "bot"}},
                "actor extra key": {**base, "actor": {**base["actor"], "email": "x@example.com"}},
                "empty organization": {**base, "organization": ""}, "organization control char": {**base, "organization": "org\u0000"},
                "long canvas": {**base, "canvas": "c" * 257}, "label too long": {**base, "actor": {**base["actor"], "label": "l" * 257}},
                "issuedAt string": {**base, "issuedAt": "1765000000000"}, "issuedAt fraction": {**base, "issuedAt": {"$now": 0.5}},
                "issuedAt NaN": {**base, "issuedAt": {"$number": "NaN"}}, "null": None, "array": [base],
            }
            for label, context in shapes.items():
                for method in METHODS:
                    result = bridge.call(method, context, inputs(12)[method])
                    failures.expect(f"context {label}: {method}", result.code, "InvalidContext")
            failures.check("a 256-unit label is accepted", bridge.call(
                "read", mine(actor={"kind": "visitor", "id": "v" * 256, "label": "é" * 256}), {"ref": "A1"}).ok)

            # Smuggled tenant fields in the input.
            for extra in ({"workbook": theirs}, {"organization": OTHER_ORG}, {"ctx": base}):
                result = bridge.call("apply", mine(), {**inputs(13)["apply"], **extra})
                failures.expect(f"input with {sorted(extra)}", result.code, "InvalidRequest")
                result = bridge.call("read", mine(), {"ref": "A1", **extra})
                failures.expect(f"read input with {sorted(extra)}", result.code, "InvalidRequest")

            # Roles: viewers read but never write, even a committed key; every other role writes.
            fresh = new_workbook()
            for method in ("create", "open", "destroy"):
                result = bridge.call(method, ctx(fresh, organization=ORG, canvas=CANVAS, role="viewer"), inputs(14)[method])
                failures.expect(f"viewer {method}", result.code, "RoleForbidden")
            failures.expect("viewer destroy of the pinned workbook", bridge.call(
                "destroy", mine(role="viewer"), {}).code, "RoleForbidden")
            failures.expect("viewer create left nothing", bridge.call(
                "inspect", ctx(fresh, organization=ORG, canvas=CANVAS), {}).code, "WorkbookNotFound")
            for request in (1, 15):
                result = bridge.call("apply", mine(role="viewer"), inputs(request)["apply"])
                failures.expect(f"viewer apply (key {request})", result.code, "RoleForbidden")
            for method in ("inspect", "resolve", "read", "export", "lastEdited"):
                result = bridge.call(method, mine(role="viewer"), inputs(16)[method])
                failures.check(f"viewer {method}", result.ok, result.describe())
            before = head(bridge, pinned)
            for n, role in enumerate(("participant", "editor", "manager", "system"), 20):
                result = bridge.call("apply", mine(role=role), inputs(n)["apply"])
                failures.check(f"{role} apply", result.ok, result.describe())
            failures.expect("four role writes committed", head(bridge, pinned), str(int(before) + 4))
            bridge.observer.merge_into(failures)
        finally:
            server.stop()

        # Nothing stored by any refused call: exactly the two created workbooks hold rows.
        holding = [path for path in databases(state) if populated(path)]
        failures.expect("objects holding rows", len(holding), len(created))
        heads = sorted(len(journal(path)) for path in holding)
        failures.expect("journal rows per created workbook (load + writes)", heads, [1, 1 + 2 + 4])
    return failures.report("tenancy")


if __name__ == "__main__":
    sys.exit(main())
