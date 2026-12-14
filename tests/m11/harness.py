"""Shared harness for the M11 gate (docs/contracts/m11.md).

The candidate is the M10 Worker build (sheets/worker/dist) run in local workerd
through the M10 caller (tests/m10/common.py). This module adds the M11 view of a
workbook (the grid of §4), the viewer that replays change sets, and the pristine
oracle with the register cut of §9."""

import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tests/m10")]
import common as m10  # noqa: E402  (tests/m10/common.py)
from common import (HOST, LIMITS, METHODS, REQUIRED_CODES, RETRYABLE, WRITES, Observer, Workerd, b,  # noqa: E402,F401
                    build, contract, ctx, databases, edit, f64, journal, new_workbook, readonly, session, short,
                    stage, tables, unbytes)


def ulps_apart(a, b):
    """Distance in units in the last place between two f64 bit patterns given as 16 hex digits."""
    def ordered(h):
        n = int(h, 16)
        return (1 << 63) - (n & ~(1 << 63)) if n >> 63 else n + (1 << 63)
    return abs(ordered(a) - ordered(b))


def same_up_to_ulps(got, want, ulps=1024):
    """Equal JSON, except that ["number", hex] values may differ by up to 1,024 ulps (about 2e-13
    relative): Wasm and native libm differ in the last bit, compounded through pow chains (5 ulps
    on saas-cohort), which CREW.md's realism rule leaves ungated."""
    if (isinstance(got, list) and isinstance(want, list) and len(got) == len(want) == 2
            and got[0] == want[0] == "number" and isinstance(got[1], str) and isinstance(want[1], str)
            and re.fullmatch("[0-9a-f]{16}", got[1]) and re.fullmatch("[0-9a-f]{16}", want[1])):
        return ulps_apart(got[1], want[1]) <= ulps
    if isinstance(got, list) and isinstance(want, list):
        return len(got) == len(want) and all(same_up_to_ulps(g, w, ulps) for g, w in zip(got, want))
    if isinstance(got, dict) and isinstance(want, dict):
        return got.keys() == want.keys() and all(same_up_to_ulps(got[k], want[k], ulps) for k in got)
    return got == want


def details(result):
    """A refusal's details object, or None when the call did not resolve to an object."""
    return result.outcome.get("details") if isinstance(result.outcome, dict) else None


ADDITIONS = json.loads((HERE / "additions.json").read_text())
M11_METHODS = METHODS + ADDITIONS["methods"]
M11_WRITES = WRITES | set(ADDITIONS["writes"])
M11_LIMITS = {**LIMITS, **ADDITIONS["limits"]}
GRID_ROWS, GRID_COLS = 150, 20
EMPTY = (["blank"], None, "General", "", None)
SEED = int(os.environ.get("M11_SEED", "49158621578"))


class Failures(m10.Failures):
    @contextlib.contextmanager
    def guard(self, label):
        """Run one check group; a candidate answer missing a field fails the group, not the step."""
        try:
            yield
        except (KeyError, TypeError, IndexError, AttributeError, ValueError) as error:
            self.append(f"{label}: the candidate's answer could not be checked ({type(error).__name__}: {short(str(error), 200)})")

    def report(self, name):
        for failure in self:
            print(f"M11 FAIL {name}: {failure}")
        print(f"M11 {name}: {len(self)} failures")
        return 1 if self else 0


# ---------------------------------------------------------------- references

def col_name(col):
    name = ""
    while col:
        col, rem = divmod(col - 1, 26)
        name = chr(65 + rem) + name
    return name


def quote(sheet):
    return "'" + sheet.replace("'", "''") + "'"


def cell_ref(sheet, row, col):
    return f"{quote(sheet)}!{col_name(col)}{row}"


def canonical(sheet, row, col):
    return f"{quote(sheet)}!${col_name(col)}${row}"


def grid_ref(sheet):
    return f"{quote(sheet)}!A1:{col_name(GRID_COLS)}{GRID_ROWS}"


def tx_of(result):
    return (result.value or {}).get("tx") if result.ok else None


# ---------------------------------------------------------------- the grid (§4)

class Grid:
    """Tabs [[id, name]] in order, names sorted, and {(sheet_id, row, col): state} of non-empty cells."""

    def __init__(self, sheets, names, cells):
        self.sheets = [list(s) for s in sheets]
        self.names = sorted(names, key=name_key)
        self.cells = cells

    def __eq__(self, other):
        if not isinstance(other, Grid):
            return NotImplemented
        return (self.sheets, self.names, self.cells) == (other.sheets, other.names, other.cells)

    def diff(self, other, limit=8):
        out = []
        if self.sheets != other.sheets:
            out.append(f"tabs {self.sheets} vs {other.sheets}")
        if self.names != other.names:
            out.append(f"names {short(self.names)} vs {short(other.names)}")
        for key in sorted(set(self.cells) | set(other.cells)):
            a, b_ = self.cells.get(key, EMPTY), other.cells.get(key, EMPTY)
            if a != b_:
                out.append(f"cell {key}: {short(list(a), 200)} vs {short(list(b_), 200)}")
                if len(out) >= limit:
                    break
        return out


def name_key(entry):
    return (entry.get("name", "").upper(), str(entry.get("scope")))


def state_of(values, formulas, formats, display, spills, r, c):
    spill = spills[r][c]
    return (values[r][c], formulas[r][c], formats[r][c], display[r][c],
            None if spill is None else (spill["rows"], spill["cols"]))


def read_grid(bridge, context, at=None):
    """The whole grid of a hosted workbook (every tab's GRID rectangle), or a failure string."""
    extra = {} if at is None else {"at": at}
    inspected = bridge.call("inspect", context, dict(extra))
    if not inspected.ok:
        return f"inspect: {inspected.describe()}"
    cells = {}
    for sheet_id, name in inspected.value["sheets"]:
        read = bridge.call("read", context, {"ref": grid_ref(name), "formulas": True, "display": True,
                                              "formats": True, "spills": True, **extra})
        if not read.ok:
            return f"read {name}: {read.describe()}"
        v = read.value
        missing = [k for k in ("values", "formulas", "display", "formats", "spills") if k not in v]
        if missing or v.get("rows") != GRID_ROWS or v.get("cols") != GRID_COLS:
            return f"read {name}: matrices {missing} missing or shape {v.get('rows')}x{v.get('cols')}"
        for r in range(GRID_ROWS):
            for c in range(GRID_COLS):
                state = state_of(v["values"], v["formulas"], v["formats"], v["display"], v["spills"], r, c)
                if state != EMPTY:
                    cells[(sheet_id, r + 1, c + 1)] = state
    names = [{k: n.get(k) for k in ("name", "scope", "definition")} for n in inspected.value["names"]]
    return Grid(inspected.value["sheets"], names, cells)


def change_state(entry):
    spill = entry.get("spill")
    return (entry.get("value"), entry.get("formula"), entry.get("format"), entry.get("display"),
            None if spill is None else (spill.get("rows"), spill.get("cols")))


def shift(cells, structure):
    """The previous grid's cells moved by the change set's structural operations (§4 Shift)."""
    out = dict(cells)
    for op in structure:
        kind = op.get("op")
        sid = op.get("sheet_id")
        if kind == "deleteSheet":
            out = {k: v for k, v in out.items() if k[0] != sid}
            continue
        if kind == "addSheet":
            continue
        at, count = op.get("at"), op.get("count")
        moved = {}
        for (s, r, c), v in out.items():
            if s != sid:
                moved[(s, r, c)] = v
                continue
            if kind == "insertRows":
                moved[(s, r + count if r >= at else r, c)] = v
            elif kind == "deleteRows":
                if r < at:
                    moved[(s, r, c)] = v
                elif r >= at + count:
                    moved[(s, r - count, c)] = v
            elif kind == "insertColumns":
                moved[(s, r, c + count if c >= at else c)] = v
            elif kind == "deleteColumns":
                if c < at:
                    moved[(s, r, c)] = v
                elif c >= at + count:
                    moved[(s, r, c - count)] = v
            else:
                raise ValueError(f"unknown structural op {kind}")
        out = moved
    return out


STRUCT_KEYS = {"insertRows": {"op", "sheet_id", "at", "count"}, "deleteRows": {"op", "sheet_id", "at", "count"},
               "insertColumns": {"op", "sheet_id", "at", "count"}, "deleteColumns": {"op", "sheet_id", "at", "count"},
               "addSheet": {"op", "sheet_id"}, "deleteSheet": {"op", "sheet_id"}}


def check_change(before, changes, after, tx):
    """Problems with one ChangeSet against the grids before and after its write (§4)."""
    out = []
    if not isinstance(changes, dict):
        return [f"changes is not an object: {short(changes)}"]
    if changes.get("tx") != tx:
        out.append(f"changes.tx {changes.get('tx')!r}, expected {tx!r}")
    structure = changes.get("structure")
    if not isinstance(structure, list) or any(not isinstance(op, dict) or set(op) != STRUCT_KEYS.get(op.get("op"), {None})
                                              for op in structure):
        return out + [f"changes.structure malformed: {short(structure)}"]
    if (after.sheets != before.sheets) != ("sheets" in changes):
        out.append(f"sheets present={'sheets' in changes} but tabs changed={after.sheets != before.sheets}")
    if "sheets" in changes and [list(s) for s in changes["sheets"]] != after.sheets:
        out.append(f"changes.sheets {short(changes['sheets'])}, tabs are {after.sheets}")
    if (after.names != before.names) != ("names" in changes):
        out.append(f"names present={'names' in changes} but names changed={after.names != before.names}")
    if "names" in changes:
        got = sorted(({k: n.get(k) for k in ("name", "scope", "definition")} for n in changes["names"]), key=name_key)
        if got != after.names:
            out.append(f"changes.names {short(got)}, names are {short(after.names)}")
    try:
        shifted = shift(before.cells, structure)
    except (TypeError, ValueError) as error:
        return out + [f"structure cannot be replayed: {error}"]
    gone = {s for s, _ in before.sheets} - {s for s, _ in after.sheets}
    born = {s for s, _ in after.sheets} - {s for s, _ in before.sheets}
    dropped = {op["sheet_id"] for op in structure if op["op"] == "deleteSheet"}
    added = {op["sheet_id"] for op in structure if op["op"] == "addSheet"}
    if not gone <= dropped or not born <= added:
        out.append(f"structure lacks deleteSheet {sorted(gone - dropped)} or addSheet {sorted(born - added)}")
    cells = changes.get("cells")
    if changes.get("truncated") is True:
        if cells is not None:
            out.append("truncated change set with cells")
        differing = sum(1 for k in set(shifted) | set(after.cells) if shifted.get(k, EMPTY) != after.cells.get(k, EMPTY))
        if differing <= LIMITS_ALL["maxChangeCells"]:
            out.append(f"truncated although only {differing} cells changed")
        return out
    if "truncated" in changes:
        out.append(f"truncated is {changes['truncated']!r}; it is either absent or true")
    if not isinstance(cells, list):
        return out + [f"changes.cells is {short(cells)}"]
    keys = [(e.get("sheet_id"), e.get("row"), e.get("col")) for e in cells]
    if keys != sorted(set(keys)):
        out.append("changes.cells are not sorted by (sheet_id, row, col) without duplicates")
    listed = dict(zip(keys, (change_state(e) for e in cells)))
    for key in sorted(set(shifted) | set(after.cells) | set(listed)):
        want = after.cells.get(key, EMPTY)
        before_state = shifted.get(key, EMPTY)
        if key in listed:
            if listed[key] != want:
                out.append(f"changes.cells {key} is {short(list(listed[key]), 200)}, the grid has {short(list(want), 200)}")
            elif before_state == want:
                out.append(f"changes.cells lists unchanged cell {key}")
        elif before_state != want:
            out.append(f"changes.cells omits {key}: {short(list(before_state), 160)} -> {short(list(want), 160)}")
        if len(out) > 12:
            out.append("...")
            break
    return out


def replay(viewer, changes):
    """A viewer grid after one ChangeSet (no checks): what a client does."""
    cells = shift(viewer.cells, changes["structure"])
    sheets = [list(s) for s in changes["sheets"]] if "sheets" in changes else viewer.sheets
    live = {s for s, _ in sheets}
    cells = {k: v for k, v in cells.items() if k[0] in live}
    for e in changes.get("cells") or []:
        state = change_state(e)
        key = (e["sheet_id"], e["row"], e["col"])
        if state == EMPTY:
            cells.pop(key, None)
        else:
            cells[key] = state
    names = [{k: n.get(k) for k in ("name", "scope", "definition")} for n in changes["names"]] \
        if "names" in changes else viewer.names
    return Grid(sheets, names, cells)


LIMITS_ALL = M11_LIMITS


# ---------------------------------------------------------------- pristine oracle (§9)

ORACLE_DIR = ROOT / "crates/diff-harness/m11/oracle"


def oracle_binary():
    """The driver binary: $M11_ORACLE when scripts/verify-m11.sh built it, else built here."""
    if os.environ.get("M11_ORACLE"):
        return Path(os.environ["M11_ORACLE"])
    target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
    subprocess.run(["cargo", "build", "--quiet", "--release", "--locked", "--manifest-path", ORACLE_DIR / "Cargo.toml"],
                   check=True, env={**os.environ, "CARGO_TARGET_DIR": str(target)})
    return target / "release/m11-oracle"


class Pristine:
    """Pristine IronCalc behind the JSON-lines driver."""

    _binary = None

    def __init__(self):
        if Pristine._binary is None:
            Pristine._binary = oracle_binary()
        self.proc = subprocess.Popen([Pristine._binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def __call__(self, **request):
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("the M11 oracle exited")
        return json.loads(line)

    def ok(self, **request):
        answer = self(**request)
        if "error" in answer:
            raise RuntimeError(f"pristine refused {request}: {answer['error']}")
        return answer["ok"]

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


def oracle_grid(dump, *, names=None):
    cells = {}
    for sid, row, col, formula, value, display, fmt, spill in dump["cells"]:
        state = (value, formula, fmt, display, None if spill is None else (spill["rows"], spill["cols"]))
        if state != EMPTY:
            cells[(sid, row, col)] = state
    return Grid(dump["sheets"], names if names is not None else dump["names"], cells)


# ---------------------------------------------------------------- the Excel #REF! forms (§2.1)

SHEET_TOKEN = r"(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)"
CELL_TOKEN = r"\$?[A-Z]{1,3}\$?[0-9]+(?::\$?[A-Z]{1,3}\$?[0-9]+)?"


def normalize_ref_errors(text, deleted_sheets=()):
    """Collapse the qualified #REF! forms (Sheet!#REF!, #REF!A5) and references to deleted tabs to a
    bare #REF!, so the seeded differential compares meaning; the golden cases check Excel's text."""
    if text is None:
        return None
    for name in deleted_sheets:
        pattern = "(?:'" + re.escape(name.replace("'", "''")) + "'|" + re.escape(name) + ")"
        text = re.sub(pattern + "!" + CELL_TOKEN, "#REF!", text, flags=re.I)
    text = re.sub(SHEET_TOKEN + r"!#REF!", "#REF!", text)
    text = re.sub(r"#REF!" + CELL_TOKEN, "#REF!", text)
    return text


def plain_definition(text):
    """A name definition without the leading = and without quotes around tab names."""
    text = text[1:] if text.startswith("=") else text
    return re.sub(r"'((?:[^']|'')+)'!", lambda m: m.group(1).replace("''", "'") + "!", text)
