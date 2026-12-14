"""M10 E10: the generated contract (docs/contracts/m10.md §8). contract.json and
contract.ts agree, are stamped with the commit they were built from, compile
under tsc --strict, describe exactly the eight methods with strict output
schemas, every required error code with its retryable flag, and the limits;
and the implementation's Sheets class satisfies SheetsContract in TypeScript."""

import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import schema
from common import (DIST, LATER, LIMITS, METHODS, REQUIRED_CODES, RETRYABLE, ROOT, WORKER, WRITES, Failures, build, contract)


def release():
    version = tomllib.loads((ROOT / "crates/engine-core/Cargo.toml").read_text())["package"]["version"]
    return f"chiselkit-sheet-{version}"


def json_problems(spec, head):
    """Everything wrong with a parsed contract.json (also run by the controls on mutants)."""
    out = []
    if not isinstance(spec, dict):
        return ["contract.json is not an object"]
    if spec.get("version") != 1:
        out.append(f"version is {spec.get('version')!r}, expected 1")
    if spec.get("commit") != head:
        out.append(f"commit is {spec.get('commit')!r}, expected HEAD {head}")
    if spec.get("engine") != release():
        out.append(f"engine is {spec.get('engine')!r}, expected {release()}")
    root = {"$defs": spec.get("$defs", {})}
    try:
        schema.check_schema(root, root)
    except schema.SchemaError as error:
        out.append(f"$defs: {error}")
    methods = spec.get("methods")
    allowed = set(METHODS) | set(LATER["methods"])
    if not isinstance(methods, dict) or not set(METHODS) <= set(methods) <= allowed:
        out.append(f"methods are {sorted(methods) if isinstance(methods, dict) else methods!r}, expected {sorted(METHODS)}"
                   f" plus only these later additions: {sorted(LATER['methods'])}")
        methods = methods if isinstance(methods, dict) else {}
    for name, method in methods.items():
        if not isinstance(method, dict):
            out.append(f"{name} is not an object")
            continue
        if method.get("write") is not (name in WRITES or name in LATER["writes"]):
            out.append(f"{name}.write is {method.get('write')!r}")
        for part in ("input", "output"):
            try:
                schema.check_schema(method.get(part), root, f"#/methods/{name}/{part}")
            except schema.SchemaError as error:
                out.append(str(error))
        if method.get("output") in (None, True, {}) or method.get("input") in (None, True, {}):
            out.append(f"{name}: input and output must be real schemas")
        try:
            lax = schema.strict_objects(method.get("output"), root, f"#/methods/{name}/output")
        except (schema.SchemaError, KeyError) as error:
            lax = [str(error)]
        if lax:
            out.append(f"{name}: output objects without additionalProperties false: {lax[:4]}")
        listed = method.get("errors")
        if not isinstance(listed, list) or not all(isinstance(c, str) for c in listed):
            out.append(f"{name}.errors is not a list of codes")
            continue
        for code, where in REQUIRED_CODES.items():
            if name in where and code not in listed:
                out.append(f"{name}.errors lacks {code}")
        unknown = set(listed) - set(spec.get("errors", {}))
        if unknown:
            out.append(f"{name}.errors lists codes missing from errors: {sorted(unknown)}")
    errors = spec.get("errors")
    if not isinstance(errors, dict):
        out.append("errors is not an object")
        errors = {}
    missing = set(REQUIRED_CODES) - set(errors)
    if missing:
        out.append(f"errors lacks {sorted(missing)}")
    for code, entry in errors.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("description"), str):
            out.append(f"errors.{code} needs a description")
            continue
        if entry.get("retryable") is not (code in RETRYABLE):
            out.append(f"errors.{code}.retryable is {entry.get('retryable')!r}, expected {code in RETRYABLE}")
    limits = spec.get("limits")
    later = {k: v for k, v in (limits or {}).items() if k not in LIMITS} if isinstance(limits, dict) else None
    if not isinstance(limits, dict) or {k: limits.get(k) for k in LIMITS} != LIMITS \
            or any(LATER["limits"].get(k) != v for k, v in later.items()):
        out.append(f"limits are {limits!r}, expected {LIMITS} plus only these later additions: {LATER['limits']}")
    try:
        schema.check_schema(spec.get("context"), root, "#/context")
        if spec.get("context") in (None, True, {}):
            out.append("context must be a real schema")
    except schema.SchemaError as error:
        out.append(str(error))
    return out


def ts_problems(text, spec, constants):
    out = []
    first = text.split("\n", 1)[0]
    want = f"// Generated from chiselkit-sheet at commit {spec.get('commit')}. Do not edit."
    if first != want:
        out.append(f"contract.ts first line is {first!r}, expected {want!r}")
    for pattern, label in ((r"^\s*import\b", "an import"), (r"\benum\s+\w+", "an enum"),
                           (r"\bnamespace\s+\w+", "a namespace"), (r"^\s*export\s+\*", "a re-export")):
        if re.search(pattern, text, re.M):
            out.append(f"contract.ts has {label}; it must be self-contained erasable TypeScript")
    want_constants = {
        "CONTRACT_COMMIT": spec.get("commit"), "ENGINE": spec.get("engine"),
        "METHODS": sorted(spec.get("methods", {})),
        "WRITE_METHODS": sorted(m for m, v in spec.get("methods", {}).items() if isinstance(v, dict) and v.get("write")),
        "ERROR_CODES": sorted(spec.get("errors", {})),
        "RETRYABLE": sorted(c for c, v in spec.get("errors", {}).items() if isinstance(v, dict) and v.get("retryable")),
        "LIMITS": spec.get("limits"),
    }
    for name, value in want_constants.items():
        got = constants.get(name)
        if isinstance(got, list) and isinstance(value, list):
            got = sorted(got)
        if got != value:
            out.append(f"contract.ts {name} is {json.dumps(got)[:200]}, contract.json says {json.dumps(value)[:200]}")
    for name in ("SheetContext", "Outcome", "ErrorCode", "SheetsContract", *(f"{m[0].upper()}{m[1:]}Input" for m in METHODS),
                 *(f"{m[0].upper()}{m[1:]}Value" for m in METHODS)):
        if not re.search(rf"export\s+(type|interface)\s+{name}\b", text):
            out.append(f"contract.ts does not export {name}")
    return out


def constants_of(path):
    script = ("const m = await import(process.argv[1]); const out = {};"
              "for (const k of ['CONTRACT_COMMIT','ENGINE','METHODS','WRITE_METHODS','ERROR_CODES','RETRYABLE','LIMITS'])"
              " out[k] = m[k] ?? null; console.log(JSON.stringify(out));")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "contract.mts"
        copy.write_text(path.read_text())
        result = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e",
                                 script, copy.as_uri()], capture_output=True, text=True)
    if result.returncode:
        return None, result.stderr[-800:]
    return json.loads(result.stdout), None


def tsc(arguments, cwd):
    binary = WORKER / "node_modules/.bin/tsc"
    if not binary.exists():
        return 1, "sheets/worker has no node_modules/.bin/tsc (typescript must be a devDependency)"
    result = subprocess.run([binary, *arguments], capture_output=True, text=True, cwd=cwd)
    return result.returncode, (result.stdout + result.stderr)[-2000:]


def main():
    failures = Failures()
    build()
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    spec = contract()
    if not failures.check("dist/contract.json exists and parses", spec is not None):
        return failures.report("contract")
    for problem in json_problems(spec, head):
        failures.append(problem)
    ts = DIST / "contract.ts"
    if failures.check("dist/contract.ts exists", ts.exists()):
        constants, error = constants_of(ts)
        if failures.check("contract.ts runs under Node's type stripping", constants is not None, error):
            for problem in ts_problems(ts.read_text(), spec, constants):
                failures.append(problem)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "contract.ts"
            copy.write_text(ts.read_text())
            alone = Path(tmp) / "alone"
            alone.mkdir()
            (alone / "contract.ts").write_text(ts.read_text())
            (alone / "tsconfig.json").write_text(json.dumps({
                "compilerOptions": {"noEmit": True, "strict": True, "target": "es2022", "module": "esnext",
                                    "moduleResolution": "bundler", "types": [], "skipLibCheck": True,
                                    "verbatimModuleSyntax": True, "erasableSyntaxOnly": True},
                "files": ["contract.ts"]}))
            code, output = tsc(["-p", str(alone / "tsconfig.json")], alone)
            failures.check("contract.ts compiles alone under tsc --strict", code == 0, output)
            check = Path(tmp) / "implements.ts"
            check.write_text(
                f'import type {{ SheetsContract }} from "{ts.as_posix()}";\n'
                f'import type {{ Sheets }} from "{(WORKER / "src/index.ts").as_posix()}";\n'
                "type Implementation = Pick<Sheets, keyof SheetsContract>;\n"
                "export const implementsContract: SheetsContract = null as unknown as Implementation;\n"
                "type Missing = Exclude<keyof SheetsContract, keyof Sheets>;\n"
                "export const nothingMissing: [Missing] extends [never] ? true : false = true;\n")
            (Path(tmp) / "tsconfig.json").write_text(json.dumps({
                "extends": (WORKER / "tsconfig.json").as_posix(),
                "compilerOptions": {"noEmit": True, "allowImportingTsExtensions": True, "strict": True,
                                    "rootDir": "/", "skipLibCheck": True,
                                    "typeRoots": [(WORKER / "node_modules/@types").as_posix(),
                                                  (WORKER / "node_modules").as_posix()]},
                "files": [check.as_posix()],
                "include": [(WORKER / "src").as_posix() + "/**/*"],
            }))
            code, output = tsc(["-p", str(Path(tmp) / "tsconfig.json")], tmp)
            failures.check("the Sheets class satisfies SheetsContract (tsc)", code == 0, output)
    return failures.report("contract")


if __name__ == "__main__":
    sys.exit(main())
