"""Reference solutions, correct and deliberately wrong, for both arms. Key side only.

The file arm solves with openpyxl and headless LibreOffice, the Sheet arm with the sheet command, each the way an agent
with only that arm's tools would. solve_step() is clock-free (used to build the key); run_session() drives a whole session
through the real step clock and leaves a run folder the scorer can score.
"""
import csv
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import openpyxl

import benchlib as B

SESSION = B.KIT / "bin/session"


# ---------------------------------------------------------------- engines
class FileEng:
    """openpyxl for edits, LibreOffice for calculation: the standard recipe."""

    def __init__(self, workdir, profile):
        self.work, self.profile = Path(workdir), Path(profile)
        self.work.mkdir(parents=True, exist_ok=True)
        self.wb = None
        self.vals = None

    def open(self, path):
        self.wb = openpyxl.load_workbook(path)
        self.vals = None
        self.src_vals = openpyxl.load_workbook(path, data_only=True)

    def cached(self, ref):
        s, c = ref.split("!")
        return self.src_vals[s][c].value

    def set(self, ref, value):
        s, c = ref.split("!")
        self.wb[s][c] = value
        self.vals = None

    def formula(self, ref):
        s, c = ref.split("!")
        return self.wb[s][c].value

    def calc(self):
        if self.vals is None:
            tmp = self.work / "calc.xlsx"
            self.wb.save(tmp)
            out = B.lo_convert(tmp, self.work / "recalc", profile=self.profile)
            self.vals = openpyxl.load_workbook(out, data_only=True)
        return self.vals

    def value(self, ref):
        s, c = ref.split("!")
        return self.calc()[s][c].value

    def count_errors(self):
        return sum(1 for ws in self.calc() for row in ws.iter_rows() for c in row if B.is_error(c.value))

    def save(self, out):
        self.wb.save(out)


def decode(v):
    kind = v[0]
    if kind == "number":
        import struct
        return struct.unpack(">d", bytes.fromhex(v[1]))[0]
    if kind in ("text", "error"):
        return v[1]
    if kind == "boolean":
        return v[1]
    return None


class SheetEng:
    """The sheet command: import, apply, read, export."""

    def __init__(self, sheet_cmd, workdir):
        self.cmd, self.work = str(sheet_cmd), Path(workdir)
        self.work.mkdir(parents=True, exist_ok=True)
        self.n = 0

    def run(self, *args):
        r = subprocess.run([self.cmd, *map(str, args)], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("sheet %s failed: %s" % (args, r.stderr or r.stdout))
        return r.stdout

    def open(self, path):
        self.run("import", path)

    def set(self, ref, value):
        self.apply({ref: value})

    def apply(self, edits):
        self.n += 1
        f = self.work / ("edits%d.json" % self.n)
        f.write_text(json.dumps([{"ref": r, "input": v if isinstance(v, str) else repr(float(v)) if isinstance(v, float) else str(v)}
                                 for r, v in edits.items()]))
        self.run("apply", "--file", f, "--diff", 0)

    def grid(self, ref):
        return json.loads(self.run("read", ref, "--json"))["values"]

    def value(self, ref):
        return decode(self.grid(ref)[0][0])

    def count_errors(self, ranges):
        return sum(1 for r in ranges for row in self.grid(r) for c in row if c[0] == "error")

    def save(self, out):
        self.run("export", out)

    def cached(self, ref):
        return self.value(ref)


def make_sheet_wrapper(home, path):
    path = Path(path)
    path.write_text('#!/bin/sh\nSHEET_HOME="%s" exec "%s" "%s" "$@"\n' % (home, shutil.which("node"), B.KIT / "lib/sheet.mjs"))
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------- sessions
def write_answer(ws, step, text, result):
    (Path(ws) / "answers" / ("step%d.md" % step)).write_text(text + "\n\nRESULT: " + result + "\n")


def pct_s(x):
    return "%.6f" % (x * 100)


def bump(eng, arm, col, pct, cascade=False):
    """Raise the raw-material index in year column col by pct and keep every later year where it was."""
    prev = chr(ord(col) - 1)
    nxt = chr(ord(col) + 1)
    if arm == "file":
        p, cur, after = eng.cached("Assumptions!%s5" % prev), eng.cached("Assumptions!%s5" % col), eng.cached("Assumptions!%s5" % nxt)
        new = cur * (1 + pct)
        eng.set("Assumptions!%s6" % col, new / p - 1)
        if not cascade:
            eng.set("Assumptions!%s6" % nxt, after / new - 1)
    else:
        edits = {"Assumptions!%s5" % col: "=%s5*(1+%s6)*%r" % (prev, col, 1 + pct)}
        if not cascade:
            edits["Assumptions!%s5" % nxt] = "=%s5*(1+%s6)*(1+%s6)" % (prev, col, nxt)
        eng.apply(edits)


def uplift(eng, arm, pct):
    """A different route to the same outcome: one new input Assumptions!E18 and every 2028 raw-material cost row scaled by (1+E18)."""
    n = 0
    if arm == "file":
        n = eng.wb["Products"].max_row - 4
    else:
        n = sum(1 for row in eng.grid("Products!A5:A400") if row[0][0] != "blank")
    edits = {"Assumptions!A18": "2028 raw-material uplift", "Assumptions!E18": pct}
    for r in range(5, 5 + n):
        edits["RMCost!E%d" % r] = "=Units!E%d*Products!$F%d*Assumptions!E$5/100/1000*(1+Assumptions!$E$18)" % (r, r)
    if arm == "file":
        for ref, v in edits.items():
            eng.set(ref, v)
    else:
        eng.apply(edits)


def dcf_step(eng, arm, step, ws, variant, errors_ranges=None):
    ws = Path(ws)
    model = ws / "model.xlsx"
    eng.open(model)
    ev0 = eng.value("Summary!B3")
    if step == 1:
        gm27, gm28 = eng.value("Summary!B7"), eng.value("Summary!B8")
        cells = "Assumptions!E13" if variant == "wrong_cause" else "Assumptions!E6, Assumptions!E5"
        write_answer(ws, 1, "The 2028 raw-material inflation input (Assumptions!E6) steps to 16%, which lifts the raw-material index "
                            "(Assumptions!E5) and the raw-material cost line.",
                     "root_cause_cells=%s; gm_2027=%s; gm_2028=%s" % (cells, pct_s(gm27), pct_s(gm28)))
        return
    col = "F" if variant == "wrong_year" else "E"
    cascade = variant == "cascade"
    ev8 = None
    if variant == "uplift":
        uplift(eng, arm, 0.08)
        if step == 3:
            ev8 = eng.value("Summary!B3")
            eng.set("Assumptions!E18", 0.05)
    else:
        if step == 3:
            bump(eng, arm, "E", 0.08)
            ev8 = eng.value("Summary!B3")
            eng.open(model) if arm == "file" else None
            pct = (1.08 * 1.05 - 1) if variant == "stacked" else 0.05
        else:
            pct = 0.08
        bump(eng, arm, col, pct, cascade)
    ev, eq, gm28 = eng.value("Summary!B3"), eng.value("Summary!B4"), eng.value("Summary!B8")
    if variant == "hardcode":
        eng.set("Model!E5", eng.value("Model!E5"))
    elif variant == "literal_formula":
        eng.set("Model!E5", "=%r" % eng.value("Model!E5"))
    out = ws / "out" / ("step%d.xlsx" % step)
    eng.save(out)
    if step == 2:
        write_answer(ws, 2, "Raised the 2028 raw-material index 8%% and held 2029+ at the original levels.",
                     "enterprise_value=%r; equity_value=%r; ev_change=%r" % (ev, eq, ev - ev0))
    else:
        write_answer(ws, 3, "5%% instead of 8%%: enterprise value is higher by the difference below.",
                     "enterprise_value=%r; ev_change_vs_8pct=%r; gm_2028=%s" % (ev, ev - ev8, pct_s(gm28)))


def repair_step(eng, arm, step, ws, variant, errors_ranges):
    ws = Path(ws)
    eng.open(ws / "budget.xlsx")
    if variant == "hardcode":
        v = eng.cached("Staffing!H8") * eng.cached("Inputs!C5")
        eng.set("Costs!H8", v)
    elif variant == "wrong_ref":
        eng.set("Costs!H8", "=Staffing!H7*Inputs!$C$5")
    else:
        eng.set("Costs!H8", "=Staffing!H8*Inputs!$C$5")
    errors = eng.count_errors(errors_ranges) if arm == "sheet" else eng.count_errors()
    eng.save(ws / "out" / "step1.xlsx")
    write_answer(ws, 1, "Costs!H8 had lost its reference to Staffing!H8; restored the pattern used by the neighbouring months.",
                 "root_cell=Costs!H8; errors_remaining=%d" % errors)


MONTHS = ["2025-%02d" % m for m in range(1, 13)]
CATS = ["Payroll", "Rent", "Software", "Travel", "Meals", "Marketing", "Professional Fees", "Insurance", "Utilities",
        "Office Supplies", "Equipment", "Taxes & Licenses"]


def sumifs(r, c):
    return "=SUMIFS(Transactions!$G:$G,Transactions!$E:$E,$A%d,Transactions!$C:$C,%s$3)" % (r, c)


def bulk_step(eng, arm, step, ws, variant, errors_ranges):
    ws = Path(ws)
    src = ws / "transactions.csv"
    rows = list(csv.reader(open(src, newline="", encoding="utf-8")))
    keep = rows if variant != "partial" else rows[:4001]
    if arm == "file":
        eng.open(ws / "summary-template.xlsx")
        t = eng.wb["Transactions"]
        for i, row in enumerate(keep):
            if i == 0:
                t.append(row)
            else:
                import datetime
                t.append([row[0], datetime.date.fromisoformat(row[1]), row[2], int(row[3]), row[4], row[5], float(row[6]), row[7] or None])
        eng.vals = None
    else:
        eng.open(ws / "summary-template.xlsx")
        use = src
        if variant == "partial":
            use = eng.work / "partial.csv"
            with open(use, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(keep)
        eng.run("import-csv", use, "Transactions!A1")
    edits = {}
    totals = {}
    for row in rows[1:]:
        totals[(row[4], row[2])] = totals.get((row[4], row[2]), 0.0) + float(row[6])
    for k, cat in enumerate(CATS):
        for i, m in enumerate(MONTHS):
            col = chr(ord("B") + i)
            ref = "Summary!%s%d" % (col, 4 + k)
            edits[ref] = round(totals.get((cat, m), 0.0), 2) if variant == "hardcoded" else sumifs(4 + k, col)
    if arm == "file":
        for ref, v in edits.items():
            eng.set(ref, v)
    else:
        eng.apply(edits)
    eng.save(ws / "out" / "step1.xlsx")
    n = len(keep) - 1
    write_answer(ws, 1, "Loaded the CSV and built the SUMIFS summary.",
                 "rows_loaded=%d; grand_total=%r" % (n, eng.value("Summary!N16")))


SOLVERS = {"A": dcf_step, "D": dcf_step, "B": repair_step, "C": bulk_step}
STEPS = {"A": 3, "D": 3, "B": 1, "C": 1}
ERROR_RANGES = ["Summary!A1:B11", "Costs!A1:O13", "PnL!A1:O14", "Staffing!A1:O20", "Sales!A1:O19", "Inputs!A1:C14"]
# Passing alternatives: other routes to the stated outcome, which the scorer must accept.
ALTERNATIVES = {"A": [("uplift", {2: "uplift", 3: "uplift"})], "D": [("uplift", {2: "uplift", 3: "uplift"})]}
VARIANTS = {
    "A": {1: ["wrong_cause"], 2: ["wrong_year", "hardcode", "literal_formula", "cascade"], 3: ["stacked"]},
    "B": {1: ["hardcode", "wrong_ref"]},
    "C": {1: ["hardcoded", "partial"]},
}
VARIANTS["D"] = VARIANTS["A"]


def make_engine(arm, session, run, workdir=None):
    run = Path(run)
    work = Path(workdir or run / "ref-work")
    if arm == "file":
        return FileEng(work, run / "lo-profile")
    wrapper = run / "sheet"
    if not wrapper.exists():
        make_sheet_wrapper(run / "sheet-home", wrapper)
    return SheetEng(wrapper, work)


def run_session(session, arm, label, variants=None):
    """Drive session through the real clock; variants maps step -> wrong variant name. Returns the run folder."""
    variants = variants or {}
    env = {**os.environ, "CHISELKIT_BENCH": str(B.BENCH)}
    subprocess.run([str(SESSION), "start", "--session", session, "--arm", arm, "--label", label], check=True, capture_output=True, env=env)
    run = B.RUNS / label
    state = json.loads((run / "run.json").read_text())
    eng = make_engine(arm, session, run)
    for step in range(1, STEPS[session] + 1):
        SOLVERS[session](eng, arm, step, state["workspace"], variants.get(step), ERROR_RANGES)
        subprocess.run([str(run / "session"), "next"], check=True, capture_output=True, env=env)
    return run
