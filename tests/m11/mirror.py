"""The oracle copy of a hosted workbook for the seeded differential (docs/contracts/m11.md §9, §12):
pristine IronCalc plus the register cut, and the generator of realistic edit sessions.

The cut, keyed on the operation as M9's is keyed on formula text:
* names follow inserted and deleted rows and columns as formulas do (register `names-adjust`):
  a shadow pristine model holds one probe formula `=ISREF(<definition>)` per name, so pristine's
  own formula adjustment computes each name's new definition, which the oracle copy then installs;
* deleting a tab drops its local names first (`delete-sheet-local-names`), and references to a
  deleted tab are compared as #REF! (`delete-sheet-refs`; the golden cases check Excel's text);
* the qualified #REF! forms are compared as a bare #REF! (`qualified-ref-error`).
Everything else is graded by pristine."""

import random
import re
from fractions import Fraction

from harness import (EMPTY, GRID_COLS, GRID_ROWS, Grid, Pristine, canonical, cell_ref, col_name, name_key,
                     normalize_ref_errors, plain_definition, quote)

PROBE = "ZzProbe"


class Mirror:
    def __init__(self, cut=True):
        self.cut = cut
        self.main = Pristine()
        self.shadow = Pristine()
        self.shadow.ok(op="addSheet", name=PROBE)
        self.sheets = [[1, "Sheet1"]]
        self.max_id = 1
        self.deleted = []
        self.names = {}  # (NAME, scope sheet id or None) -> {"name", "scope", "definition"}
        self.probes = {}  # same key -> probe row in the shadow
        self.evaluate()

    def close(self):
        self.main.close()
        self.shadow.close()

    # ------------------------------------------------------------ helpers
    def sheet_id(self, name):
        for sid, n in self.sheets:
            if n.upper() == name.upper():
                return sid
        raise KeyError(name)

    def shadow_dump(self):
        self.shadow.ok(op="evaluate")
        return self.shadow.ok(op="dump")

    def shadow_id(self, name):
        for sid, n in self.shadow_dump()["sheets"]:
            if n.upper() == name.upper():
                return sid
        raise KeyError(name)

    def evaluate(self):
        self.main.ok(op="evaluate")

    # ------------------------------------------------------------ operations
    def apply(self, op):
        """Apply one abstract operation to the oracle copy; returns the pristine refusal or None."""
        kind = op["kind"]
        if kind == "input":
            return self.main(op="input", sheet=self.sheet_id(op["sheet"]), row=op["row"], col=op["col"],
                             input=op["input"]).get("error")
        if kind == "setFormat":
            sid = self.sheet_id(op["sheet"])
            for row in range(op["top"], op["bottom"] + 1):
                for col in range(op["left"], op["right"] + 1):
                    error = self.main(op="setFormat", sheet=sid, row=row, col=col, format=op["format"]).get("error")
                    if error:
                        return error
            return None
        if kind in ("insertRows", "deleteRows", "insertColumns", "deleteColumns"):
            error = self.main(op=kind, sheet=self.sheet_id(op["sheet"]), at=op["at"], count=op["count"]).get("error")
            if error:
                return error
            self.shadow.ok(op=kind, sheet=self.shadow_id(op["sheet"]), at=op["at"], count=op["count"])
            self.follow_names()
            return None
        if kind == "addSheet":
            index = op.get("index", len(self.sheets))
            error = self.main(op="addSheet", name=op["name"], index=index, id=self.max_id + 1).get("error")
            if error:
                return error
            self.max_id += 1
            self.sheets.insert(index, [self.max_id, op["name"]])
            self.shadow.ok(op="addSheet", name=op["name"])
            return None
        if kind == "renameSheet":
            sid = self.sheet_id(op["sheet"])
            error = self.main(op="renameSheet", sheet=sid, name=op["name"]).get("error")
            if error:
                return error
            self.shadow.ok(op="renameSheet", sheet=self.shadow_id(op["sheet"]), name=op["name"])
            for entry in self.sheets:
                if entry[0] == sid:
                    entry[1] = op["name"]
            self.follow_names()
            return None
        if kind == "deleteSheet":
            sid = self.sheet_id(op["sheet"])
            for key in [k for k in self.names if k[1] == sid and self.cut]:
                self.main.ok(op="deleteName", name=self.names[key]["name"], scope=sid)
                self.drop_probe(key)
                del self.names[key]
            error = self.main(op="deleteSheet", sheet=sid).get("error")
            if error:
                return error
            self.shadow.ok(op="deleteSheet", sheet=self.shadow_id(op["sheet"]))
            self.deleted.append(op["sheet"])
            self.sheets = [s for s in self.sheets if s[0] != sid]
            self.follow_names()
            return None
        if kind == "moveSheet":
            sid = self.sheet_id(op["sheet"])
            error = self.main(op="moveSheet", sheet=sid, index=op["index"]).get("error")
            if error:
                return error
            entry = next(s for s in self.sheets if s[0] == sid)
            self.sheets.remove(entry)
            self.sheets.insert(op["index"], entry)
            return None
        if kind == "defineName":
            scope = None if op["scope"] is None else self.sheet_id(op["scope"])
            key = (op["name"].upper(), scope)
            if key in self.names:
                self.main.ok(op="deleteName", name=self.names[key]["name"], scope=scope)
                self.drop_probe(key)
            error = self.main(op="defineName", name=op["name"], scope=scope,
                              definition=op["definition"].lstrip("=")).get("error")
            if error:
                return error
            self.names[key] = {"name": op["name"], "scope": scope, "definition": op["definition"].lstrip("="),
                               "installed": op["definition"].lstrip("=")}
            row = max(self.probes.values(), default=0) + 1
            self.probes[key] = row
            self.shadow.ok(op="input", sheet=self.shadow_id(PROBE), row=row, col=1,
                           input=f"=ISREF({op['definition'].lstrip('=')})")
            return None
        if kind == "deleteName":
            scope = None if op["scope"] is None else self.sheet_id(op["scope"])
            key = (op["name"].upper(), scope)
            error = self.main(op="deleteName", name=self.names[key]["name"], scope=scope).get("error")
            if error:
                return error
            self.drop_probe(key)
            del self.names[key]
            return None
        raise ValueError(f"unknown operation {kind}")

    def drop_probe(self, key):
        row = self.probes.pop(key)
        self.shadow.ok(op="input", sheet=self.shadow_id(PROBE), row=row, col=1, input="")

    def follow_names(self):
        """Install each name's adjusted definition (the register's names-adjust cut)."""
        if not self.cut:
            return
        dump = self.shadow_dump()
        probe = self.shadow_id(PROBE)
        texts = {row: formula for sid, row, col, formula, *_ in dump["cells"] if sid == probe and col == 1}
        for key, row in self.probes.items():
            text = texts[row]
            match = re.fullmatch(r"=ISREF\((.*)\)", text or "")
            if not match:
                raise RuntimeError(f"probe for {key} reads {text!r}")
            adjusted = match.group(1)
            entry = self.names[key]
            entry["definition"] = adjusted
            meaning = "#REF!" if "#REF!" in normalize_ref_errors(adjusted, self.deleted) else adjusted
            if meaning == entry.get("installed"):
                continue
            entry["installed"] = meaning
            self.main.ok(op="deleteName", name=entry["name"], scope=key[1])
            self.main.ok(op="defineName", name=entry["name"], scope=key[1], definition=meaning)

    # ------------------------------------------------------------ expected grid
    def expected(self):
        self.evaluate()
        dump = self.main.ok(op="dump")
        cells = {}
        for sid, row, col, formula, value, display, fmt, spill in dump["cells"]:
            if row > GRID_ROWS or col > GRID_COLS:
                raise RuntimeError(f"the generator left the grid: {sid}!{col_name(col)}{row}")
            state = (value, normalize_ref_errors(formula, self.deleted), fmt, display,
                     None if spill is None else (spill["rows"], spill["cols"]))
            if state != EMPTY:
                cells[(sid, row, col)] = state
        if [list(s) for s in dump["sheets"]] != self.sheets:
            raise RuntimeError(f"mirror tabs {self.sheets} differ from pristine {dump['sheets']}")
        names = [{"name": e["name"], "scope": e["scope"],
                  "definition": plain_definition(normalize_ref_errors(e["definition"], self.deleted))}
                 for e in self.names.values()]
        return Grid(self.sheets, names, cells)


def normalized_candidate(grid, deleted):
    cells = {k: (v[0], normalize_ref_errors(v[1], deleted), *v[2:]) for k, v in grid.cells.items()}
    names = [{"name": n["name"], "scope": n["scope"],
              "definition": plain_definition(normalize_ref_errors(n["definition"] or "", deleted))}
             for n in grid.names]
    return Grid(grid.sheets, names, cells)


# ------------------------------------------------------------ display comparison (§3, register classes)

FORMATS = {"0.00": ("fixed", 2), "#,##0.00": ("fixed", 2), "0": ("fixed", 0), "#,##0": ("fixed", 0),
           "0.0%": ("fixed", 3), "0%": ("fixed", 2), "$#,##0.00": ("fixed", 2), "0.000": ("fixed", 3),
           "yyyy-mm-dd": ("date", 0), "m/d/yyyy": ("date", 0), "0.00E+00": ("sci", 2)}


def number_of(value):
    import struct
    return struct.unpack(">d", bytes.fromhex(value[1]))[0] if value and value[0] == "number" else None


def general_ok(display):
    """Excel's General rule (§3): at most 11 characters, not counting a leading minus."""
    body = display[1:] if display.startswith("-") else display
    return len(body) <= 11


def display_comparable(state):
    """Whether pristine's display of this cell is in a register class (General beyond 11 characters,
    a rounding tie); such cells are graded by the formats step's Excel table instead."""
    value, _, fmt, display, _ = state
    x = number_of(value)
    if x is None:
        return True
    if fmt == "General":
        return general_ok(display)
    kind, places = FORMATS.get(fmt, (None, None))
    if kind is None:
        return False
    exact = Fraction(x)
    if kind == "sci":
        if x == 0:
            return True
        e = 0
        mag = abs(exact)
        while mag >= 10:
            mag /= 10
            e += 1
        while mag < 1:
            mag *= 10
            e -= 1
        exact = mag
    if kind == "date":
        return True
    scaled = abs(exact) * 10 ** places
    return scaled - int(scaled) != Fraction(1, 2)


def compare(candidate, expected, deleted):
    """Problems between a hosted grid and the oracle copy's expected grid."""
    got = normalized_candidate(candidate, deleted)
    out = []
    if got.sheets != expected.sheets:
        out.append(f"tabs: hosted {got.sheets}, oracle {expected.sheets}")
    if sorted(got.names, key=name_key) != sorted(expected.names, key=name_key):
        out.append(f"names: hosted {sorted(got.names, key=name_key)}, oracle {sorted(expected.names, key=name_key)}")
    for key in sorted(set(got.cells) | set(expected.cells)):
        a, e = got.cells.get(key, EMPTY), expected.cells.get(key, EMPTY)
        if a == e:
            continue
        if a[:3] == e[:3] and a[4] == e[4] and not display_comparable(e):
            continue
        out.append(f"cell {key}: hosted {list(a)}, oracle {list(e)}")
        if len(out) > 10:
            break
    return out


# ------------------------------------------------------------ the generator

WORDS = ["North", "South", "Q1", "Q2", "Total", "Revenue", "Cost", "Units", "Price", "Region", "Margin", "Plan"]
FUNCS = ["SUM", "AVERAGE", "MAX", "MIN", "COUNT"]


class Generator:
    """Realistic seeded edit sessions: a few tabs of numbers, labels and formulas referring to cells,
    ranges, other tabs and names; inserts and deletes of rows and columns; tab and name changes;
    number formats. Values stay multiples of 1/16 and the used area stays inside the grid."""

    def __init__(self, seed, mirror):
        self.rng = random.Random(seed)
        self.m = mirror
        self.extent = {}  # sheet name -> (max row, max col) with content
        self.used_names = {"SHEET1"}
        self.counter = 0

    def fresh_sheet_name(self):
        while True:
            self.counter += 1
            name = self.rng.choice(["Tab{}", "Plan {}", "Data{}", "Q Sales {}"]).format(self.counter)
            if name.upper() not in self.used_names:
                self.used_names.add(name.upper())
                return name

    def sheet(self):
        return self.rng.choice(self.m.sheets)[1]

    def note(self, sheet, row, col):
        r, c = self.extent.get(sheet, (0, 0))
        self.extent[sheet] = (max(r, row), max(c, col))

    def ref(self, here):
        rng = self.rng
        sheet = here if rng.random() < 0.75 or len(self.m.sheets) == 1 else self.sheet()
        prefix = "" if sheet == here else quote(sheet) + "!"
        r, c = rng.randint(1, 30), rng.randint(1, 8)
        kind = rng.random()
        if kind < 0.5:
            dollar = rng.random() < 0.3
            return prefix + ("$" if dollar else "") + col_name(c) + ("$" if dollar else "") + str(r)
        if kind < 0.85:
            r2, c2 = r + rng.randint(0, 8), c + rng.randint(0, 2)
            return f"{rng.choice(FUNCS)}({prefix}{col_name(c)}{r}:{col_name(c2)}{r2})"
        if kind < 0.93:
            return f"SUM({prefix}{col_name(c)}:{col_name(c)})"
        return f"SUM({prefix}{r}:{r})"

    def formula(self, here):
        rng = self.rng
        names = [e["name"] for k, e in self.m.names.items() if k[1] is None]
        if names and rng.random() < 0.2:
            name = rng.choice(names)
            return f"=SUM({name})*{rng.choice([1, 2, 4])}"
        parts = [self.ref(here) for _ in range(rng.randint(1, 3))]
        text = "=" + rng.choice(["+", "-", "*"]).join(parts)
        if rng.random() < 0.15:
            text = f"=IFERROR({text[1:]},-1)"
        if rng.random() < 0.1:
            text = f"=SEQUENCE({rng.randint(2, 3)},{rng.randint(1, 2)})"
        return text

    def value(self):
        rng = self.rng
        roll = rng.random()
        if roll < 0.55:
            return str(rng.randint(-40, 400))
        if roll < 0.7:
            return str(rng.randint(-200, 800) / 4)
        if roll < 0.85:
            return rng.choice(WORDS)
        return rng.choice(["TRUE", "FALSE", "8%", "12.5%", "$1,250.50", "2024-03-15", "1E+20"])

    def op(self):
        rng, m = self.rng, self.m
        roll = rng.random()
        sheet = self.sheet()
        max_row, max_col = self.extent.get(sheet, (0, 0))
        if roll < 0.5:
            row, col = rng.randint(1, 30), rng.randint(1, 8)
            self.note(sheet, row + 3, col + 2)
            text = self.formula(sheet) if rng.random() < 0.45 else self.value()
            return {"kind": "input", "sheet": sheet, "row": row, "col": col, "input": text}
        if roll < 0.57:
            top, left = rng.randint(1, 30), rng.randint(1, 8)
            bottom, right = top + rng.randint(0, 4), left + rng.randint(0, 2)
            self.note(sheet, bottom, right)
            return {"kind": "setFormat", "sheet": sheet, "top": top, "left": left, "bottom": bottom, "right": right,
                    "format": rng.choice(list(FORMATS))}
        if roll < 0.82:
            kind = rng.choice(["insertRows", "deleteRows", "insertColumns", "deleteColumns"])
            count = rng.randint(1, 3)
            rows = kind.endswith("Rows")
            limit = (max_row if rows else max_col)
            if kind.startswith("insert") and limit + count > (GRID_ROWS - 10 if rows else GRID_COLS - 3):
                kind = kind.replace("insert", "delete")
            at = rng.randint(1, max(1, limit))
            if kind.startswith("insert"):
                self.extent[sheet] = (max_row + count, max_col) if rows else (max_row, max_col + count)
            return {"kind": kind, "sheet": sheet, "at": at, "count": count}
        if roll < 0.92:
            choice = rng.random()
            if choice < 0.35 and len(m.sheets) < 4:
                name = self.fresh_sheet_name()
                return {"kind": "addSheet", "name": name, "index": rng.randint(0, len(m.sheets))}
            if choice < 0.6:
                name = self.fresh_sheet_name()
                self.extent[name] = self.extent.pop(sheet, (0, 0))
                return {"kind": "renameSheet", "sheet": sheet, "name": name}
            if choice < 0.75 and len(m.sheets) > 1:
                self.extent.pop(sheet, None)
                return {"kind": "deleteSheet", "sheet": sheet}
            return {"kind": "moveSheet", "sheet": sheet, "index": rng.randint(0, len(m.sheets) - 1)}
        if m.names and rng.random() < 0.25:
            key = rng.choice(sorted(m.names, key=str))
            entry = m.names[key]
            scope = None if key[1] is None else next(n for s, n in m.sheets if s == key[1])
            return {"kind": "deleteName", "name": entry["name"], "scope": scope}
        r, c = rng.randint(1, 25), rng.randint(1, 6)
        target = rng.choice(m.sheets)[1]
        if rng.random() < 0.5:
            definition = f"={quote(target)}!${col_name(c)}${r}"
        else:
            definition = f"={quote(target)}!${col_name(c)}${r}:${col_name(c + rng.randint(0, 2))}${r + rng.randint(1, 6)}"
        scope = None if rng.random() < 0.8 else target
        return {"kind": "defineName", "name": f"nm_{rng.choice(['rate', 'block', 'base', 'cap'])}{rng.randint(1, 4)}",
                "scope": scope, "definition": definition}

    def batch(self):
        """One batch of operations, each applied to the mirror as it is drawn (a batch runs in order)."""
        size = 1 if self.rng.random() < 0.8 else self.rng.randint(2, 4)
        ops = []
        for _ in range(size):
            op = self.op()
            error = self.m.apply(op)
            if error:
                raise RuntimeError(f"the generator drew an operation pristine refuses: {op}: {error}")
            ops.append(op)
        return ops


def entry(op):
    """The hosted apply entry of one abstract operation (§2)."""
    kind = op["kind"]
    if kind == "input":
        return {"ref": cell_ref(op["sheet"], op["row"], op["col"]), "input": op["input"]}
    if kind == "setFormat":
        ref = f"{quote(op['sheet'])}!{col_name(op['left'])}{op['top']}:{col_name(op['right'])}{op['bottom']}"
        return {"op": "setFormat", "ref": ref, "format": op["format"]}
    if kind in ("insertRows", "deleteRows"):
        return {"op": kind, "ref": f"{quote(op['sheet'])}!{op['at']}:{op['at'] + op['count'] - 1}"}
    if kind in ("insertColumns", "deleteColumns"):
        return {"op": kind, "ref": f"{quote(op['sheet'])}!{col_name(op['at'])}:{col_name(op['at'] + op['count'] - 1)}"}
    if kind == "addSheet":
        return {"op": "addSheet", "name": op["name"], "index": op["index"]}
    if kind == "renameSheet":
        return {"op": "renameSheet", "sheet": op["sheet"], "name": op["name"]}
    if kind == "deleteSheet":
        return {"op": "deleteSheet", "sheet": op["sheet"]}
    if kind == "moveSheet":
        return {"op": "moveSheet", "sheet": op["sheet"], "index": op["index"]}
    if kind == "defineName":
        return {"op": "defineName", "name": op["name"], "scope": op["scope"], "definition": op["definition"]}
    if kind == "deleteName":
        return {"op": "deleteName", "name": op["name"], "scope": op["scope"]}
    raise ValueError(kind)
