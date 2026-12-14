"""M12 contract step (docs/contracts/m12.md §1, §11, §12): the generated contract lists exactly the
nineteen methods with fork and importCsv writes, M11's limits plus exactly M12's, the new codes with
their method lists, none retryable; then M11's contract step (which runs M10's) over the same build,
so every method has closed output schemas and contract.ts compiles under tsc --strict."""

import copy
import os
import subprocess
import sys

from harness import ADDITIONS, M12_LIMITS, M12_METHODS, M12_WRITES, ROOT, Failures, build, contract

COMMON = {"InvalidContext", "TenantMismatch", "WorkbookNotFound", "Deleted", "InvalidRequest", "RequestTooLarge",
          "EngineMismatch", "MigrationFailed", "EngineUnavailable"}
REFS = {"MissingSheet", "InvalidReference", "MissingName", "AmbiguousName", "NonRangeName"}
RETRYABLE = {"EngineUnavailable", "EngineMismatch", "MigrationFailed"}
NEW_CODES = {
    "fork": COMMON | {"RoleForbidden", "WorkbookExists", "WorkbookTooLarge"},
    "importCsv": (COMMON - {"RequestTooLarge"}) | REFS | {"RoleForbidden", "RequestMismatch", "NotSingleCell", "CellTooLong",
                                                          "FormulaNestingExceeded", "ResultTooLarge", "Conflict",
                                                          "InvalidCsv", "ImportTooLarge", "WorkbookTooLarge"},
    "stats": set(COMMON),
    "digest": set(COMMON),
    "open": {"ImportTooLarge", "WorkbookTooLarge"},
    "apply": {"WorkbookTooLarge"},
    "revertTo": {"WorkbookTooLarge"},
}
NOT_FOR = {"importCsv": {"BatchLimitExceeded", "InvalidEdit", "InvalidStructure", "FormatAreaExceeded", "DeltaTooLarge",
                         "RequestTooLarge"}}


def problems(spec):
    out = []
    methods = spec.get("methods") if isinstance(spec, dict) else None
    if not isinstance(methods, dict) or sorted(methods) != sorted(M12_METHODS):
        return [f"methods {sorted(methods) if isinstance(methods, dict) else methods!r}, expected {sorted(M12_METHODS)}"]
    for name, method in methods.items():
        if not isinstance(method, dict):
            out.append(f"{name} is not an object")
            continue
        if method.get("write") is not (name in M12_WRITES):
            out.append(f"{name}.write is {method.get('write')!r}")
        listed = set(method.get("errors") or [])
        missing = NEW_CODES.get(name, set()) - listed
        if missing:
            out.append(f"{name}.errors lacks {sorted(missing)}")
        extra = NOT_FOR.get(name, set()) & listed
        if extra:
            out.append(f"{name}.errors lists {sorted(extra)}, which m12.md §11 leaves out")
    if spec.get("limits") != M12_LIMITS:
        out.append(f"limits {spec.get('limits')}, expected {M12_LIMITS}")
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
    for label, mutate in (("a missing method", lambda s: s["methods"].pop("digest", None)),
                          ("a stray limit", lambda s: s["limits"].__setitem__("maxRows", 1)),
                          ("a changed M12 limit", lambda s: s["limits"].__setitem__("maxCells", 1)),
                          ("WorkbookTooLarge retryable",
                           lambda s: s["errors"].setdefault("WorkbookTooLarge", {}).__setitem__("retryable", True)),
                          ("fork not a write", lambda s: s["methods"].get("fork", {}).__setitem__("write", False)),
                          ("importCsv listing RequestTooLarge",
                           lambda s: s["methods"].get("importCsv", {}).setdefault("errors", []).append("RequestTooLarge"))):
        bad = copy.deepcopy(spec)
        try:
            mutate(bad)
        except (AttributeError, KeyError, TypeError):
            pass
        failures.check(f"control: the checker refuses {label}", problems(bad))
    m11 = subprocess.run([sys.executable, "-B", "contract.py"], cwd=ROOT / "tests/m11", capture_output=True, text=True,
                         env={**os.environ, "M10_BUILT": "1"})
    failures.check("M11's contract step (and M10's) over the M12 build", m11.returncode == 0, (m11.stdout + m11.stderr)[-1500:])
    return failures.report("contract")


if __name__ == "__main__":
    sys.exit(main())
