"""M11 contract step (docs/contracts/m11.md §1, §10, §11): the generated contract lists exactly the
fifteen methods with revertTo a write, M10's limits plus exactly M11's, the new codes with their
method lists and retryable flags; then M10's contract step (tests/m10/contract.py) runs over the same
build, so every method, the new ones included, has closed output schemas and contract.ts compiles
under tsc --strict and agrees with contract.json."""

import os
import subprocess
import sys

from harness import ROOT, ADDITIONS, M11_LIMITS, M11_METHODS, M11_WRITES, RETRYABLE, Failures, build, contract

# M12 may add exactly what tests/m12/additions.json lists (docs/contracts/m12.md §1); M11's parts stay exact.
import json  # noqa: E402
LATER = json.loads((ROOT / "tests/m12/additions.json").read_text())

COMMON = {"InvalidContext", "TenantMismatch", "WorkbookNotFound", "Deleted", "InvalidRequest", "RequestTooLarge",
          "EngineMismatch", "MigrationFailed", "EngineUnavailable"}
REFS = {"MissingSheet", "InvalidReference", "MissingName", "AmbiguousName", "NonRangeName"}
NEW_CODES = {
    "apply": {"InvalidStructure", "FormatAreaExceeded", "Conflict", "MissingSheet", "MissingName"},
    "revertTo": COMMON | {"RoleForbidden", "RequestMismatch", "Conflict", "DeltaTooLarge", "ResultTooLarge",
                          "FormulaNestingExceeded"},
    "changesSince": COMMON | {"ChangesUnavailable"},
    "head": set(COMMON),
    "describe": COMMON | {"BudgetUnverified"},
    "traceCell": COMMON | REFS | {"NotSingleCell"},
    "verifyIntegrity": set(COMMON),
}
NOT_FOR = {"revertTo": {"NotSingleCell", "InvalidEdit", "BatchLimitExceeded", "CellTooLong", "FormatAreaExceeded"}}


def problems(spec):
    out = []
    methods = spec.get("methods") if isinstance(spec, dict) else None
    if not isinstance(methods, dict) or not set(M11_METHODS) <= set(methods) <= set(M11_METHODS) | set(LATER["methods"]):
        return [f"methods {sorted(methods) if isinstance(methods, dict) else methods!r}, expected {sorted(M11_METHODS)}"
                f" plus only these later additions: {LATER['methods']}"]
    for name, method in methods.items():
        if method.get("write") is not (name in M11_WRITES or name in LATER["writes"]):
            out.append(f"{name}.write is {method.get('write')!r}")
        listed = set(method.get("errors") or [])
        missing = NEW_CODES.get(name, set()) - listed
        if missing:
            out.append(f"{name}.errors lacks {sorted(missing)}")
        extra = NOT_FOR.get(name, set()) & listed
        if extra:
            out.append(f"{name}.errors lists {sorted(extra)}, which m11.md §10 leaves out")
    limits = spec.get("limits") if isinstance(spec.get("limits"), dict) else {}
    if {k: limits.get(k) for k in M11_LIMITS} != M11_LIMITS \
            or any(LATER["limits"].get(k) != v for k, v in limits.items() if k not in M11_LIMITS):
        out.append(f"limits {spec.get('limits')}, expected {M11_LIMITS} plus only these later additions: {LATER['limits']}")
    errors = spec.get("errors") or {}
    for code in ADDITIONS["errors"]:
        entry = errors.get(code)
        if not isinstance(entry, dict) or entry.get("retryable") is not False:
            out.append(f"errors.{code} missing or retryable")
    if {c for c, e in errors.items() if isinstance(e, dict) and e.get("retryable")} != RETRYABLE:
        out.append("retryable codes changed")
    return out


def main():
    failures = Failures()
    build()
    spec = contract()
    if not failures.check("dist/contract.json exists", spec is not None):
        return failures.report("contract")
    failures.extend(problems(spec))
    # Controls: the checker must refuse a contract missing a method, with a stray limit or a new code retryable.
    import copy
    for label, mutate in (("a missing method", lambda s: s["methods"].pop("head", None)),
                          ("a stray limit", lambda s: s["limits"].__setitem__("maxRows", 1)),
                          ("Conflict retryable", lambda s: s["errors"].setdefault("Conflict", {}).__setitem__("retryable", True)),
                          ("revertTo not a write", lambda s: s["methods"].get("revertTo", {}).__setitem__("write", False))):
        bad = copy.deepcopy(spec)
        try:
            mutate(bad)
        except (AttributeError, KeyError, TypeError):
            pass
        failures.check(f"control: the checker refuses {label}", problems(bad))
    m10 = subprocess.run([sys.executable, "-B", "contract.py"], cwd=ROOT / "tests/m10", capture_output=True, text=True,
                         env={**os.environ, "M10_BUILT": "1"})
    failures.check("M10's contract step over the M11 build", m10.returncode == 0, (m10.stdout + m10.stderr)[-1500:])
    return failures.report("contract")


if __name__ == "__main__":
    sys.exit(main())
