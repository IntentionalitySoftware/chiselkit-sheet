"""M10 oracle-side controls (docs/contracts/m10.md §14). No candidate is needed.

1. The schema subset validator accepts and refuses known values.
2. The release check refuses every routed or public deploy shape.
3. The envelope/contract checker flags rejections, extra keys, untyped codes,
   missing retryable flags and size details.
4. The workerd harness, on a gate-owned mock engine (tests/m10/mock): RPC over
   the Service Binding, bytes, concurrent batches, dropped calls, the default
   fetch, the probe, the trap hook and the overload proxy, a SIGKILL restart;
   and the detectors bite on the mock's bad modes."""

import subprocess
import sys
import tempfile
from pathlib import Path

from common import HERE, ROOT, Failures, Result, Workerd, b, envelope_problems, new_workbook, ctx, stage, unbytes
import schema

# A minimal module exporting answer() -> 42, written at run time (no binary in the repo).
ANSWER_WASM = bytes.fromhex("0061736d01000000" "010501600001 7f" "03020100" "070a0106616e7377657200 00"
                            "0a06010400412a0b".replace(" ", ""))


def schema_controls(failures):
    root = {"$defs": {"tx": {"type": "string", "pattern": "^(0|[1-9][0-9]*)$"}}}
    value_schema = {"type": "object", "additionalProperties": False, "required": ["tx", "rows"],
                    "properties": {"tx": {"$ref": "#/$defs/tx"}, "rows": {"type": "integer", "minimum": 0},
                                   "bytes": {"type": "bytes"},
                                   "values": {"type": "array", "items": {"type": "array", "prefixItems": [
                                       {"enum": ["number", "text"]}, {"type": "string"}], "items": False}}}}
    good = {"tx": "12", "rows": 2, "bytes": b(b"PK"), "values": [["number", "3ff0000000000000"]]}
    cases = [
        (good, True),
        ({**good, "extra": 1}, False),
        ({"tx": "012", "rows": 2}, False),
        ({"tx": "1"}, False),
        ({"tx": "1", "rows": 1.5}, False),
        ({"tx": "1", "rows": True}, False),
        ({"tx": "1", "rows": 1, "bytes": "PK"}, False),
        ({"tx": "1", "rows": 1, "values": [["number", "x", "y"]]}, False),
        ({"tx": "1", "rows": 1, "values": [["bool", "x"]]}, False),
    ]
    for value, valid in cases:
        got = not schema.errors(value, value_schema, root)
        failures.expect(f"schema control {value!r}"[:120], got, valid)
    try:
        schema.check_schema({"type": "object", "patternProperties": {}}, {})
        failures.append("schema control: an unknown keyword was accepted")
    except schema.SchemaError:
        pass
    try:
        schema.check_schema({"$ref": "#/$defs/missing"}, {"$defs": {}})
        failures.append("schema control: a dangling $ref was accepted")
    except schema.SchemaError:
        pass
    failures.expect("strict objects control", schema.strict_objects(
        {"type": "object", "properties": {"a": {"type": "object"}}, "additionalProperties": False}, {}),
        ["#/properties/a"])


def envelope_controls(failures):
    spec = {"errors": {"InvalidRequest": {"retryable": False}, "EngineUnavailable": {"retryable": True},
                       "BatchLimitExceeded": {"retryable": False}},
            "methods": {"apply": {"errors": ["InvalidRequest", "EngineUnavailable", "BatchLimitExceeded"],
                                  "output": {"type": "object", "additionalProperties": False,
                                             "properties": {"tx": {"type": "string"}}, "required": ["tx"]}}}}

    def result(outcome, settled="resolved"):
        return Result("apply", {"settled": settled, "outcome": outcome, "error": "boom"})

    good = [result({"ok": True, "value": {"tx": "1"}}),
            result({"ok": False, "code": "InvalidRequest", "message": "bad edits"}),
            result({"ok": False, "code": "EngineUnavailable", "message": "trap", "details": {"retryable": True}}),
            result({"ok": False, "code": "BatchLimitExceeded", "message": "501 edits",
                    "details": {"limit": "maxEdits", "max": 500}})]
    bad = [result(None, "rejected"),
           result({"ok": True, "value": {"tx": "1"}, "extra": 1}),
           result({"ok": True, "value": {"tx": 1}}),
           result({"ok": "yes", "value": 1}),
           result({"ok": False, "code": "Nope", "message": "x"}),
           result({"ok": False, "code": "InvalidRequest"}),
           result({"ok": False, "code": "InvalidRequest", "message": ""}),
           result({"ok": False, "code": "EngineUnavailable", "message": "trap"}),
           result({"ok": False, "code": "BatchLimitExceeded", "message": "too many"}),
           result({"ok": False, "code": "InvalidRequest", "message": "x", "details": "text"})]
    for i, r in enumerate(good):
        failures.check(f"envelope control: good outcome {i} was flagged", not envelope_problems("apply", r, spec),
                       envelope_problems("apply", r, spec))
    for i, r in enumerate(bad):
        failures.check(f"envelope control: bad outcome {i} was not flagged", envelope_problems("apply", r, spec))


def harness_controls(failures):
    with tempfile.TemporaryDirectory() as tmp:
        dist = Path(tmp) / "dist"
        dist.mkdir()
        (dist / "sheets.mjs").write_text((HERE / "mock/sheets.mjs").read_text())
        (dist / "engine.wasm").write_bytes(ANSWER_WASM)
        workbook = new_workbook()
        context = ctx(workbook)

        # Good mode: wiring.
        directory = stage(Path(tmp) / "good", dist=dist, host={"mode": "good"}, trap=True)
        server = Workerd(directory)
        bridge = server.start()
        try:
            failures.expect("mock create", bridge.call("create", context, {}).outcome,
                            {"ok": True, "value": {"tx": "-1", "rows": 0}})
            opened = bridge.call("open", context, {"format": "xlsx", "bytes": b(bytes(range(256)) * 40)})
            failures.expect("bytes reach the engine over RPC", opened.value, {"tx": "0", "length": 10240})
            exported = bridge.call("export", context, {})
            failures.expect("bytes come back over RPC", unbytes(exported.value["bytes"]), b"PK\x03\x04")
            calls = [("apply", [context, {"requestId": i, "edits": []}]) for i in range(1, 9)]
            txs = sorted(int(r.value["tx"]) for r in bridge.batch(calls))
            failures.expect("eight concurrent calls in one invocation", txs, list(range(8)))
            bridge.drop("apply", [context, {"requestId": 9, "edits": []}])
            bridge.detach("apply", [context, {"requestId": 10, "edits": []}])
            for path, method in (("/", "GET"), ("/mcp/x/wb", "POST"), ("/anything", "PUT")):
                failures.expect(f"mock default fetch {method} {path}", bridge.fetch(method, path)["status"], 404)
            probe = bridge.probe()
            failures.expect("probe exports", probe.get("exports"), ["Sheets", "WorkbookObject", "default"])
            failures.check("probe sees the undeclared method", "secret" in probe.get("sheetsMethods", []), probe)
            failures.check("probe sees the entrypoint", probe.get("sheetsIsEntrypoint") is True, probe)
            failures.check("undeclared lastEdited shape is flagged",
                           envelope_problems("lastEdited", bridge.call("lastEdited", context, {}), None))
            failures.expect("engine call", bridge.call("inspect", context, {}).value, {"answer": 42})
            bridge.control("armTrap", 0)
            trapped = bridge.call("inspect", context, {})
            failures.expect("injected trap becomes EngineUnavailable", trapped.code, "EngineUnavailable")
            failures.expect("a recycled instance answers", bridge.call("inspect", context, {}).value, {"answer": 42})
            stats = bridge.control("stats")["outcome"]
            failures.expect("trap hook counters", {k: stats[k] for k in ("instances", "traps", "poisonedCalls")},
                            {"instances": 2, "traps": 1, "poisonedCalls": 0})
            bridge.control("armOverload", 3)
            for i in range(3):
                failures.expect(f"stub failure {i} becomes EngineUnavailable",
                                bridge.call("read", context, {}).code, "EngineUnavailable")
            counted = bridge.call("read", context, {}).value
            failures.check("dropped call and batch reached the object", counted and counted["rows"] in (9, 10), counted)
        finally:
            server.kill()
        server = Workerd(directory)
        bridge = server.start()
        try:
            after = bridge.call("read", context, {}).value
            failures.check("writes survive SIGKILL", after and after["rows"] == counted["rows"], (after, counted))
        finally:
            server.stop()

        # Bad modes: the detectors must bite.
        for mode, method, label in (("throw", "inspect", "a thrown error"), ("rethrow", "read", "an escaped stub error"),
                                    ("keep", "inspect", "a reused trapped instance")):
            directory = stage(Path(tmp) / mode, dist=dist, host={"mode": mode}, trap=True)
            server = Workerd(directory)
            bridge = server.start()
            try:
                if mode == "rethrow":
                    bridge.control("armOverload", 1)
                if mode == "keep":
                    bridge.call("inspect", context, {})
                    bridge.control("armTrap", 0)
                    bridge.call("inspect", context, {})
                result = bridge.call(method, context, {})
                stats = bridge.control("stats")["outcome"]
                bit = bool(envelope_problems(method, result, None)) or (mode == "keep" and stats["poisonedCalls"] > 0)
                failures.check(f"detector control: {label} was not detected", bit, (result.raw, stats))
            finally:
                server.stop()


def main():
    failures = Failures()
    schema_controls(failures)
    envelope_controls(failures)
    rc = subprocess.run([sys.executable, "-B", ROOT / "scripts/check-sheets-deploy.py", "--self-test"]).returncode
    failures.check("release check self-test", rc == 0)
    harness_controls(failures)
    if not failures:
        print("M10 controls OK (schema subset, release check, envelope checker, workerd harness on the mock: "
              "RPC, bytes, batches, dropped calls, 404, probe, trap hook, overload proxy, SIGKILL; "
              "thrown, escaped and poisoned-instance detectors bite)")
    return failures.report("controls")


if __name__ == "__main__":
    sys.exit(main())
