"""Load, validate and canonicalize the M9 Excel deviation register (tests/m9/excel_deviations.toml).

    python3 -B tests/m9/register.py           # validate the TOML and check the JSON sibling
    python3 -B tests/m9/register.py --write   # regenerate tests/m9/excel_deviations.json

The JSON sibling is what the Rust oracles include_str! (crates/diff-harness/register.rs).
It is generated from the TOML and nothing else, so the two cannot drift silently.
"""

import json
import math
import platform
import re
import struct
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOML = HERE / "excel_deviations.toml"
JSON = HERE / "excel_deviations.json"

CLASSES = {"crash", "hang", "nan-render", "nan-bits", "signed-zero", "precision", "excel-function",
           "cancellation"}
OUTCOMES = ("trap", "hang")
ERRORS = {"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A", "#SPILL!",
          "#CALC!", "#CIRC!", "#ERROR!", "#N/IMPL!"}
TOP = {"version", "deviation"}
REQUIRED = {"id", "formula", "pristine", "excel", "class", "reason", "ruling", "source"}
OPTIONAL = {"cells", "excel_also", "pristine_native", "pristine_wasm"}
ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
REF = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
# A pristine value that depends on the CPU (NaN bits) is recorded per host architecture.
ARCHS = ("x86_64", "aarch64")


def host_arch():
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "x64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    require(arch in ARCHS, f"no recorded pristine for host architecture {machine!r}")
    return arch


class RegisterError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise RegisterError(message)


def is_value(v):
    """An M2 value (docs/contracts/m2.md): the exact JSON shapes, nothing looser."""
    if not isinstance(v, list) or not v or not isinstance(v[0], str):
        return False
    tag, rest = v[0], v[1:]
    if tag == "blank":
        return rest == []
    if len(rest) != 1:
        return False
    x = rest[0]
    if tag == "number":
        return isinstance(x, str) and re.fullmatch(r"[0-9a-f]{16}", x) is not None
    if tag == "text":
        return isinstance(x, str)
    if tag == "boolean":
        return isinstance(x, bool)
    if tag == "error":
        return x in ERRORS
    return False


def is_pristine(v):
    return v in OUTCOMES or is_value(v)


def number(bits):
    return struct.unpack(">d", bytes.fromhex(bits))[0]


def oracle_input(value):
    """The literal an oracle receives instead of a listed formula.

    Always formula-shaped, so formula identity (ISFORMULA, M2 formula lists) is unchanged:
    numbers as the shortest round-trip repr, text as ="..." with doubled quotes,
    TRUE/FALSE, and error literals. register_check.py and the diff-harness unit test
    verify that each one evaluates to identical bits in pristine IronCalc.
    """
    tag = value[0]
    if tag == "number":
        x = number(value[1])
        require(math.isfinite(x), f"non-finite Excel number {value}")
        return "=" + repr(x)
    if tag == "text":
        return '="' + value[1].replace('"', '""') + '"'
    if tag == "boolean":
        return "=TRUE" if value[1] else "=FALSE"
    if tag == "error":
        return "=" + value[1]
    raise RegisterError(f"a formula cell cannot hold {value} in Excel")


def column(ref):
    m = REF.fullmatch(ref)
    n = 0
    for ch in m[1]:
        n = n * 26 + ord(ch) - 64
    return int(m[2]), n


def validate(doc, allow_tbd=False):
    require(isinstance(doc, dict) and set(doc) == TOP, f"top-level keys must be {sorted(TOP)}, got {sorted(doc)}")
    require(doc["version"] == 1, "version must be 1")
    entries = doc["deviation"]
    require(isinstance(entries, list) and entries, "no [[deviation]] entries")
    ids, formulas = set(), set()
    for e in entries:
        where = f"deviation {e.get('id', '?')!r}"
        require(isinstance(e, dict), f"{where}: not a table")
        unknown = set(e) - REQUIRED - OPTIONAL
        require(not unknown, f"{where}: unknown keys {sorted(unknown)}")
        missing = REQUIRED - set(e)
        require(not missing, f"{where}: missing keys {sorted(missing)}")
        for key in ("id", "formula", "class", "reason", "ruling", "source"):
            require(isinstance(e[key], str) and e[key].strip(), f"{where}: {key} must be a non-empty string")
        require(ID.fullmatch(e["id"]) is not None, f"{where}: id must be lowercase kebab-case")
        require(e["id"] not in ids, f"{where}: duplicate id")
        ids.add(e["id"])
        f = e["formula"]
        require(f == f.strip() and f.startswith("="), f"{where}: formula must be trimmed and start with =")
        require(f not in formulas, f"{where}: duplicate formula {f!r} (the oracle cut keys on it)")
        formulas.add(f)
        require(e["class"] in CLASSES, f"{where}: unknown class {e['class']!r}")
        cells = e.get("cells", {})
        require(isinstance(cells, dict), f"{where}: cells must be a table")
        for ref, text in cells.items():
            require(REF.fullmatch(ref) is not None and ref != "A1", f"{where}: bad context cell {ref!r}")
            require(isinstance(text, str), f"{where}: context input {ref} must be a string")
        require(is_value(e["excel"]), f"{where}: excel is not an M2 value: {e['excel']!r}")
        also = e.get("excel_also", [])
        require(isinstance(also, list) and all(is_value(v) for v in also),
                f"{where}: excel_also must be a list of M2 values")
        accepted = [e["excel"], *also]
        require(len({json.dumps(v) for v in accepted}) == len(accepted), f"{where}: repeated Excel value")
        for v in accepted:
            oracle_input(v)
        split = [k for k in ("pristine_native", "pristine_wasm") if k in e]
        require(len(split) in (0, 2), f"{where}: pristine_native and pristine_wasm go together")
        if split:
            require(e["pristine"] == "split", f"{where}: with per-target values pristine must be \"split\"")
            per_arch = {}
            for key in split:
                v = e[key]
                if isinstance(v, dict):
                    require(set(v) == set(ARCHS), f"{where}: {key} per architecture needs exactly {ARCHS}")
                    require(v[ARCHS[0]] != v[ARCHS[1]], f"{where}: {key} is equal on every architecture")
                per_arch[key] = v if isinstance(v, dict) else dict.fromkeys(ARCHS, v)
            require(any(per_arch["pristine_native"][a] != per_arch["pristine_wasm"][a] for a in ARCHS),
                    f"{where}: split pristine values are equal")
            observed = [per_arch[k][a] for a in ARCHS for k in ("pristine_native", "pristine_wasm")]
        else:
            observed = [e["pristine"]]
        if observed == ["TBD"] and allow_tbd:
            continue
        for p in observed:
            require(is_pristine(p), f"{where}: pristine must be an M2 value, \"trap\" or \"hang\": {p!r}")
        require(any(p not in accepted for p in observed),
                f"{where}: pristine {observed[0]!r} already meets Excel; not a deviation")
    return entries


def abnormal(v):
    """A recorded or measured pristine outcome in the failure class "fails abnormally"."""
    return v in OUTCOMES


def same_pristine(recorded, measured):
    """Whether a measured pristine outcome matches the record. A trap and a hang are one class,
    "fails abnormally": on an absurd input whether pristine runs out of address space before the
    10 s clock or after it depends on the host's load, so timing cannot separate them. A value
    still matches only itself, and a value never matches a failure."""
    return recorded == measured or (abnormal(recorded) and abnormal(measured))


def pristine_for(e, target, arch=None):
    """Recorded pristine outcome on 'native' or 'wasm', on this host's architecture by default."""
    v = e.get(f"pristine_{target}", e["pristine"])
    return v[arch or host_arch()] if isinstance(v, dict) else v


def load(path=TOML, allow_tbd=False):
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    return doc, validate(doc, allow_tbd)


def canonical(doc):
    out = {"version": doc["version"], "deviation": []}
    for e in doc["deviation"]:
        row = dict(e)
        row.setdefault("cells", {})
        row.setdefault("excel_also", [])
        row["cells"] = dict(sorted(row["cells"].items(), key=lambda kv: column(kv[0])))
        row["oracle_input"] = oracle_input(e["excel"])
        out["deviation"].append(row)
    return json.dumps(out, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def check_json(doc, have=None):
    want = canonical(doc)
    if have is None:
        have = JSON.read_text(encoding="utf-8") if JSON.exists() else None
    require(have == want, f"{JSON.relative_to(HERE.parents[1])} is stale; run python3 -B tests/m9/register.py --write")


def selftest(doc):
    """Schema negative controls: each single-defect copy of the register must be refused."""
    import copy

    def first(**change):
        bad = copy.deepcopy(doc)
        for key, value in change.items():
            if value is None:
                bad["deviation"][0].pop(key, None)
            else:
                bad["deviation"][0][key] = value
        return bad

    dup = copy.deepcopy(doc)
    dup["deviation"].append(copy.deepcopy(dup["deviation"][0]))
    formula = copy.deepcopy(doc)
    formula["deviation"][1]["formula"] = formula["deviation"][0]["formula"]
    extra = copy.deepcopy(doc)
    extra["note"] = "x"
    e0 = doc["deviation"][0]
    cases = {
        "unknown key": first(comment="x"), "missing ruling": first(ruling=None),
        "empty ruling": first(ruling=" "), "duplicate id": dup, "duplicate formula": formula,
        "unknown class": first(**{"class": "vibes"}), "bad excel": first(excel=["number", "1"]),
        "bad excel_also": first(excel_also=[["error", "#OOPS!"]]), "blank excel": first(excel=["blank"]),
        "TBD pristine": first(pristine="TBD"), "pristine meets Excel": first(pristine=e0["excel"]),
        "untrimmed formula": first(formula=" " + e0["formula"]), "unknown top-level key": extra,
        "context in A1": first(cells={"A1": "1"}),
        "per-architecture pristine missing aarch64": first(
            pristine="split", pristine_native=["error", "#NUM!"],
            pristine_wasm={"x86_64": ["number", "4008000000000000"]}),
        "per-architecture pristine equal on both": first(
            pristine="split", pristine_native=["error", "#NUM!"],
            pristine_wasm={"x86_64": ["number", "4008000000000000"], "aarch64": ["number", "4008000000000000"]}),
        "per-architecture pristine meets Excel everywhere": first(
            pristine="split", pristine_native=e0["excel"], excel_also=[["text", "M9"]],
            pristine_wasm={"x86_64": e0["excel"], "aarch64": ["text", "M9"]}),
    }
    for name, bad in cases.items():
        try:
            validate(bad)
        except RegisterError:
            continue
        raise RegisterError(f"schema control accepted: {name}")
    drift = json.loads(canonical(doc))
    drift["deviation"][0]["oracle_input"] = "=0"
    try:
        check_json(doc, json.dumps(drift, indent=1, sort_keys=True, ensure_ascii=True) + "\n")
    except RegisterError:
        return len(cases) + 1
    raise RegisterError("schema control accepted: a drifted JSON sibling")


def main(argv):
    doc, entries = load()
    if argv[1:] == ["--write"]:
        JSON.write_text(canonical(doc), encoding="utf-8")
    elif argv[1:]:
        raise SystemExit("usage: register.py [--write]")
    check_json(doc)
    controls = selftest(doc)
    print(f"M9 register schema OK: {len(entries)} deviations, JSON sibling in sync, "
          f"{controls} schema controls refused")


if __name__ == "__main__":
    main(sys.argv)
