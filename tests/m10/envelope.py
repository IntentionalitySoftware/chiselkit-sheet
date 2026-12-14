"""M10 E11: the outcome envelope on every method (docs/contracts/m10.md §2, §8).
Valid and malformed calls on all eight methods resolve (never reject) to typed
outcomes that validate against the generated contract, and the contract's
input and context schemas agree with what the Worker accepts."""

import sys
import tempfile
from pathlib import Path

import schema
from common import METHODS, Failures, b, build, contract, ctx, new_workbook, session

UNDEF = {"$undefined": True}


def valid_inputs(n):
    return {"create": {}, "open": {"format": "csv", "bytes": b(b"1,2\n3,=A1+B1\n")}, "inspect": {},
            "resolve": {"ref": "B2"}, "read": {"ref": "A1:B2", "limit": 4, "formulas": True},
            "apply": {"requestId": n, "edits": [{"ref": "A1", "input": str(n)}]}, "export": {},
            "lastEdited": {"ref": "A1:B2", "limit": 4}, "destroy": {}}


BAD_INPUTS = {
    "create": [{"format": "csv"}, {"anything": 1}],
    "open": [{}, {"format": "ods", "bytes": b(b"x")}, {"format": "xlsx"}, {"format": "xlsx", "bytes": "UEsDBA=="},
             {"format": "xlsx", "bytes": [80, 75]}, {"format": "csv", "bytes": b(b"1"), "name": "x"}],
    "inspect": [{"ref": "A1"}],
    "resolve": [{}, {"ref": 1}, {"ref": None}, {"ref": "A1", "limit": 1}],
    "read": [{}, {"ref": ["A1"]}, {"ref": "A1", "limit": "5"}, {"ref": "A1", "limit": 1.5}, {"ref": "A1", "limit": 0},
             {"ref": "A1", "limit": 10001}, {"ref": "A1", "formulas": "yes"}, {"ref": "A1", "extra": True}],
    "apply": [{}, {"requestId": 1}, {"edits": []}, {"requestId": 1, "edits": {}},
              {"requestId": 1, "edits": [{"ref": "A1"}]}, {"requestId": 1, "edits": [{"input": "1"}]},
              {"requestId": 1, "edits": [{"ref": "A1", "input": 1}]},
              {"requestId": 1, "edits": [{"ref": "A1", "input": "1", "style": "bold"}]},
              {"requestId": 1, "edits": ["A1=1"]}, {"requestId": -1, "edits": []}, {"requestId": 1, "edits": [], "tx": "1"}],
    "export": [{"format": "csv"}],
    "lastEdited": [{}, {"ref": 3}, {"ref": "A1", "limit": -1}, {"ref": "A1", "formulas": True}],
    "destroy": [{"force": True}, {"workbook": "wb_00000000000000000000000000000000"}],
}
SHAPE_ONLY = [None, 7, "text", [], [1, 2], True]


def main():
    failures = Failures()
    build()
    spec = contract()
    if not failures.check("dist/contract.json exists", spec is not None):
        return failures.report("envelope")
    root = {"$defs": spec.get("$defs", {})}
    with tempfile.TemporaryDirectory() as tmp:
        bridge, server = session(Path(tmp))
        try:
            workbook = new_workbook()
            pinned = ctx(workbook)
            failures.check("create", bridge.call("create", pinned, {}).ok)
            agreement = []
            for i, method in enumerate(METHODS):
                payload = valid_inputs(100 + i)[method]
                fresh = ctx(new_workbook()) if method in ("open", "destroy") else pinned
                result = bridge.call(method, fresh, payload)
                failures.check(f"valid {method} succeeds", result.ok, result.describe())
                agreement.append((method, payload, result))
                for bad in BAD_INPUTS[method] + SHAPE_ONLY:
                    target = ctx(new_workbook()) if method in ("create", "open", "destroy") else pinned
                    result = bridge.call(method, target, bad)
                    failures.expect(f"{method} input {str(bad)[:80]}", result.code, "InvalidRequest")
                    agreement.append((method, bad, result))
                for label, args in (("no arguments", []), ("no input", [pinned]), ("undefined input", [pinned, UNDEF]),
                                    ("undefined context", [UNDEF, payload]), ("null context", [None, payload]),
                                    ("context as text", ["wb", payload])):
                    if method == "destroy":
                        args = [ctx(new_workbook()) if a is pinned else a for a in args]
                    result = bridge.raw(method, args)
                    want = "InvalidContext" if "context" in label or label == "no arguments" else "InvalidRequest"
                    failures.expect(f"{method} with {label}", result.code, want)
            # The contract's input schemas agree with the Worker's InvalidRequest verdicts.
            for method, payload, result in agreement:
                if not result.resolved:
                    continue
                accepted = schema.errors(payload, spec["methods"][method]["input"], root) == []
                refused = result.code == "InvalidRequest"
                failures.check(f"contract input schema for {method} agrees on {str(payload)[:80]}",
                               accepted != refused, (accepted, result.code))
            # The context schema agrees on shape defects.
            base = {**pinned, "issuedAt": 1765000000000}
            for context, valid in ((base, True), ({**base, "version": 2}, False), ({**base, "extra": 1}, False),
                                   ({**base, "workbook": "wb_x"}, False), ({**base, "role": "owner"}, False),
                                   ({**base, "actor": {"kind": "agent", "id": "a", "label": "b", "x": 1}}, False),
                                   ({**base, "issuedAt": 1.5}, False), ({**base, "organization": ""}, False)):
                failures.expect(f"contract context schema on {str(context)[:100]}",
                                schema.errors(context, spec.get("context", {}), root) == [], valid)
            bridge.observer.merge_into(failures)
            failures.check("every outcome was checked against the contract", bridge.observer.count > 100,
                           bridge.observer.count)
        finally:
            server.stop()
    return failures.report("envelope")


if __name__ == "__main__":
    sys.exit(main())
