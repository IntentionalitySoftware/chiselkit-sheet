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
import fspec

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
        """One transaction; returns its tx number."""
        self.n += 1
        f = self.work / ("edits%d.json" % self.n)
        f.write_text(json.dumps([{"ref": r, "input": v if isinstance(v, str) else repr(float(v)) if isinstance(v, float) else str(v)}
                                 for r, v in edits.items()]))
        import re
        return int(re.search(r"as tx (\d+)", self.run("apply", "--file", f, "--diff", 0)).group(1))

    def grid(self, ref, at=None):
        extra = ["--at", at] if at is not None else []
        return json.loads(self.run("read", ref, *extra, "--json"))["values"]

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


# ---------------------------------------------------------------- session F: a long what-if session with history
def f_resolve(edits, current):
    """{ref: absolute new value} for one what-if; relative edits apply to the value the cell holds now."""
    out = {}
    for e in edits:
        c = e["cell"]
        out[c] = e["set"] if "set" in e else current(c) * e["mul"] if "mul" in e else current(c) + e["add"]
    return out


def f_log(eng, data=None):
    p = Path(eng.work) / "fsession.json"
    if data is not None:
        p.write_text(json.dumps(data))
        return data
    return json.loads(p.read_text()) if p.exists() else {"steps": {}}


def f_answer(ws, step, res, text):
    write_answer(ws, step, text, "enterprise_value=%r; equity_value=%r; equity_per_share=%r" % tuple(res))


def f_lines(pairs):
    return "\n".join("CHANGED: %s | %r | %r" % (ref, o, c) for ref, o, c in pairs)


def f_most(evs, base, variant):
    seq = [base] + [evs[i] for i in range(1, fspec.N_WHATIF + 1)]
    moves = sorted(((abs(seq[i] - seq[i - 1]), i, seq[i] - seq[i - 1]) for i in range(1, len(seq))), reverse=True)
    _, step, change = moves[1] if variant == "wrong_step" else moves[0]
    return step, change


def f_step(eng, arm, step, ws, variant, errors_ranges=None):
    ws = Path(ws)
    n = fspec.N_WHATIF
    log = f_log(eng)
    st = log["steps"]
    work = Path(eng.work)
    sheet = arm == "sheet"
    if step <= n:
        text, edits = fspec.WHATIFS[step - 1]
        if variant == "slip":
            edits = edits[:-1]
        if sheet:
            if step == 1:
                eng.open(ws / "model.xlsx")
                log["tx"] = {"0": 0}
                log["base"] = decode_one(eng.grid("Summary!B3")[0][0])
            applied = f_resolve(edits, eng.value)
            log["tx"][str(step)] = eng.apply(applied)
            res = [decode_one(r[0]) for r in eng.grid("Summary!B3:B5")]
        else:
            eng.open(ws / "model.xlsx" if step == 1 else work / ("state%d.xlsx" % (step - 1)))
            if step == 1:
                log["base"] = eng.cached("Summary!B3")
            applied = f_resolve(edits, eng.formula)
            for ref, v in applied.items():
                eng.set(ref, v)
            res = [eng.value("Summary!B%d" % r) for r in (3, 4, 5)]
            eng.save(work / ("state%d.xlsx" % step))
        st[str(step)] = {"edits": applied, "result": res}
        f_log(eng, log)
        f_answer(ws, step, res, "Applied: " + text)
        return
    k = step - n
    evs = {i: st[str(i)]["result"] for i in range(1, n + 1)}
    replay = variant == "replay"
    if k == 1:
        at = fspec.BACK_TO + 1 if variant == "wrong_state" else fspec.BACK_TO
        if replay and sheet:
            eng.run("revert", log["tx"][str(at)])
            res = [decode_one(r[0]) for r in eng.grid("Summary!B3:B5")]
            eng.run("revert", log["tx"][str(n)])
        elif replay:
            eng.open(ws / "model.xlsx")
            for i in range(1, at + 1):
                for ref, v in st[str(i)]["edits"].items():
                    eng.set(ref, v)
            res = [eng.value("Summary!B%d" % r) for r in (3, 4, 5)]
        elif sheet:
            res = [decode_one(r[0]) for r in eng.grid("Summary!B3:B5", at=str(log["tx"][str(at)]))]
        else:
            res = evs[at]
        f_answer(ws, step, res, "Valuation as it stood after step %d." % at)
    elif k == 2:
        pairs = f_changed(eng, ws, log, n, sheet, variant)
        if variant == "missing_line":
            pairs = pairs[:-1]
        write_answer(ws, step, f_lines(pairs), "changed_inputs=%d" % len(pairs))
    elif k == 3:
        step_no, change = f_most({i: evs[i][0] for i in evs}, log["base"], variant)
        write_answer(ws, step, "Step %d moved the enterprise value the most." % step_no, "step=%d; ev_change=%r" % (step_no, change))
    elif k == 4:
        drop = fspec.WITHOUT + 1 if variant == "wrong_without" else fspec.WITHOUT
        if sheet:
            back = {ref: eng.value(ref) for ref in st[str(drop)]["edits"]}
            orig = {ref: decode_one(eng.grid(ref, at="0")[0][0]) for ref in back}
            eng.apply(orig)
            res = [decode_one(r[0]) for r in eng.grid("Summary!B3:B5")]
            eng.apply(back)
        else:
            eng.open(ws / "model.xlsx")
            for i in range(1, n + 1):
                if i != drop:
                    for ref, v in st[str(i)]["edits"].items():
                        eng.set(ref, v)
            res = [eng.value("Summary!B%d" % r) for r in (3, 4, 5)]
        f_answer(ws, step, res, "Valuation without the change of step %d." % drop)
    else:
        at = fspec.RESTORE - 1 if variant == "wrong_restore" else n if variant == "no_restore" else fspec.RESTORE
        out = ws / "out" / "restored.xlsx"
        if sheet:
            if replay:
                eng.run("revert", log["tx"][str(at)])
                eng.save(out)
            elif variant == "hardcode":
                eng.apply({"Summary!B3": evs[at][0]})
                eng.save(out)
            else:
                eng.run("export", out, "--at", log["tx"][str(at)])
            res = [decode_one(r[0]) for r in eng.grid("Summary!B3:B5", at=str(log["tx"][str(at)]))] if not replay else evs[at]
        else:
            if replay:
                eng.open(ws / "model.xlsx")
                for i in range(1, at + 1):
                    for ref, v in st[str(i)]["edits"].items():
                        eng.set(ref, v)
                eng.save(out)
            else:
                shutil.copy(work / ("state%d.xlsx" % at), out)
                if variant == "hardcode":
                    eng.open(out)
                    eng.set("Summary!B3", evs[at][0])
                    eng.save(out)
            res = evs[at]
        f_answer(ws, step, res, "Restored the workbook to the state after step %d." % at)


def decode_one(v):
    return decode(v)


def f_changed(eng, ws, log, n, sheet, variant):
    """[(Sheet!Cell, original, current)] for every typed-in cell that now differs from the original model."""
    st = log["steps"]
    if sheet:
        import re
        cells = []
        try:
            text = eng.run("changes", 0, "--inputs", "--all")
            pattern = r"\s+(\S+!\S+) = "
        except RuntimeError:
            # the change feed refuses a window this large ("reload instead"): ask which cells were last set after the import
            text = "\n".join(eng.run("last-edited", rng, "--since", 0) for rng in ("Assumptions!A1:J24", "Products!A1:J274"))
            pattern = r"(\S+!\S+): tx "
        for ln in text.splitlines():
            m = re.match(pattern, ln)
            if m and m.group(1) not in cells:
                cells.append(m.group(1))
        boxes = {}
        for c in cells:
            sh, a = c.split("!")
            boxes.setdefault(sh, []).append(B.split_coord(a))
        grids = {}
        for sh, rc in boxes.items():
            r1, r2, c1, c2 = min(r for r, _ in rc), max(r for r, _ in rc), min(c for _, c in rc), max(c for _, c in rc)
            rng = "%s!%s:%s" % (sh, B.coord(r1, c1), B.coord(r2, c2))
            grids[sh] = (r1, c1, eng.grid(rng, at="0"), eng.grid(rng))
        pairs = []
        for c in cells:
            sh, a = c.split("!")
            r, col = B.split_coord(a)
            r1, c1, g0, g1 = grids[sh]
            pairs.append((c, decode_one(g0[r - r1][col - c1]), decode_one(g1[r - r1][col - c1])))
    else:
        orig = openpyxl.load_workbook(ws / "model.xlsx")
        cur = openpyxl.load_workbook(Path(eng.work) / ("state%d.xlsx" % n))
        pairs = []
        for sh in orig:
            for row in sh.iter_rows():
                for c in row:
                    v = c.value
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        w = cur[sh.title][c.coordinate].value
                        if w != v:
                            pairs.append(("%s!%s" % (sh.title, c.coordinate), v, w))
    if variant == "stale_value":
        first = {}
        for i in range(1, n + 1):
            for ref, v in st[str(i)]["edits"].items():
                first.setdefault(ref, v)
        pairs = [(c, o, first.get(c, w)) for c, o, w in pairs]
    return pairs


# ---------------------------------------------------------------- session G: the largest supported workbook
def g_step(eng, arm, step, ws, variant, errors_ranges=None):
    ws = Path(ws)
    sheet = arm == "sheet"
    path = ws / "network.xlsx"
    if step == 1:
        eng.open(path)
        if sheet:
            aug, sep = (decode_one(eng.grid("Summary!E%d" % r)[0][0]) for r in (12, 13))
            k = 5 + 600 - 1
            for lo in (5, 305):
                hi = min(lo + 299, k)
                eng.apply({"LaneSummary!D%d" % r: "=SUMIFS(Shipments!$L$5:$L$7404,Shipments!$C$5:$C$7404,A%d,Shipments!$B$5:$B$7404,9)" % r
                           for r in range(lo, hi + 1)})
            lane = [(decode_one(a[0]), decode_one(b[0])) for a, b in zip(eng.grid("LaneSummary!A5:A604"), eng.grid("LaneSummary!D5:D604"))]
        else:
            aug, sep = eng.cached("Summary!E12"), eng.cached("Summary!E13")
            sh = eng.src_vals["Shipments"]
            tot = {}
            for r in range(5, sh.max_row + 1):
                if sh["B%d" % r].value == 9:
                    tot[sh["C%d" % r].value] = tot.get(sh["C%d" % r].value, 0.0) + sh["L%d" % r].value
            lane = list(tot.items())
        if variant == "wrong_lanes":
            if sheet:
                ann = [(decode_one(a[0]), decode_one(b[0])) for a, b in zip(eng.grid("LaneSummary!A5:A604"), eng.grid("LaneSummary!C5:C604"))]
            else:
                ls = eng.src_vals["LaneSummary"]
                ann = [(ls["A%d" % r].value, ls["C%d" % r].value) for r in range(5, 605)]
            lane = ann
        top = [x for x, _ in sorted(lane, key=lambda t: -t[1])[:3]]
        cells = "Rates!G10" if variant == "wrong_cause" else "Rates!C13"
        write_answer(ws, 1, "September's fuel surcharge (Rates!C13) is 24% against 8.8% to 11.2% in other months; lane costs are September totals.",
                     "root_cause_cells=%s; aug_cost_per_tonne=%r; sept_cost_per_tonne=%r; top_lanes=%s" % (cells, aug, sep, ",".join(top)))
        return
    mem = Path(eng.work) / "g.json"
    d = json.loads(mem.read_text()) if mem.exists() else {}
    pct = 0.25 if step == 2 else 0.10
    adjust = variant == "adjust"
    surcharge = 0.24 * (1 - pct)
    if variant == "wrong_cut":
        surcharge = 0.24 - pct * 0.1
    if variant == "stacked" and step == 3:
        surcharge = 0.24 * 0.75 * 0.9
    target = "Rates!C12" if variant == "wrong_month" else "Rates!C13"
    if adjust:
        full = {"Rates!H13": "Sep surcharge cut", "Rates!I13": pct, "Rates!C13": "=0.24*(1-I13)"}
        edits = full if step == 2 or not sheet else {"Rates!I13": pct}
    else:
        edits = {target: surcharge}
    if sheet:
        if step == 2:
            d["fy0"] = decode_one(eng.grid("Summary!D17")[0][0])
        eng.apply(edits)
        fy, sep = (decode_one(eng.grid(r)[0][0]) for r in ("Summary!D17", "Summary!E13"))
        if variant == "hardcode":
            eng.apply({"Summary!D17": fy, "Summary!E13": sep})
    else:
        eng.open(path)
        if step == 2:
            d["fy0"] = eng.cached("Summary!D17")
        for ref, v in edits.items():
            eng.set(ref, v)
        fy, sep = eng.value("Summary!D17"), eng.value("Summary!E13")
        if variant == "hardcode":
            eng.set("Summary!D17", fy)
            eng.set("Summary!E13", sep)
    eng.save(ws / "out" / ("step%d.xlsx" % step))
    if sheet and variant == "hardcode":
        eng.apply({"Summary!D17": "=SUM(D5:D16)", "Summary!E13": "=D13/C13"})
    if step == 2:
        d["fy25"] = fy
        write_answer(ws, 2, "Cut the September surcharge by a quarter of its level.",
                     "fy_cost=%r; sept_cost_per_tonne=%r; fy_cost_change=%r" % (fy, sep, fy - d["fy0"]))
    else:
        write_answer(ws, 3, "10 percent instead of 25 percent.",
                     "fy_cost=%r; sept_cost_per_tonne=%r; fy_cost_change_vs_25pct=%r" % (fy, sep, fy - d["fy25"]))
    mem.write_text(json.dumps(d))


SOLVERS = {"A": dcf_step, "D": dcf_step, "B": repair_step, "C": bulk_step, "F": f_step, "G": g_step}
STEPS = {"A": 3, "D": 3, "B": 1, "C": 1, "F": fspec.N_STEPS, "G": 3}
ERROR_RANGES = ["Summary!A1:B11", "Costs!A1:O13", "PnL!A1:O14", "Staffing!A1:O20", "Sales!A1:O19", "Inputs!A1:C14"]
# Passing alternatives: other routes to the stated outcome, which the scorer must accept.
ALTERNATIVES = {"A": [("uplift", {2: "uplift", 3: "uplift"})], "D": [("uplift", {2: "uplift", 3: "uplift"})],
                "F": [("replay", {21: "replay", 24: "replay", 25: "replay"})], "G": [("adjust", {2: "adjust", 3: "adjust"})]}
VARIANTS = {
    "A": {1: ["wrong_cause"], 2: ["wrong_year", "hardcode", "literal_formula", "cascade"], 3: ["stacked"]},
    "B": {1: ["hardcode", "wrong_ref"]},
    "C": {1: ["hardcoded", "partial"]},
}
VARIANTS["D"] = VARIANTS["A"]
VARIANTS["F"] = {20: ["slip"], 21: ["wrong_state"], 22: ["stale_value", "missing_line"], 23: ["wrong_step"], 24: ["wrong_without"],
                 25: ["wrong_restore", "no_restore", "hardcode"]}
VARIANTS["G"] = {1: ["wrong_cause", "wrong_lanes"], 2: ["wrong_cut", "wrong_month", "hardcode"], 3: ["stacked"]}
# Steps that must fail as a consequence of a wrong variant, besides the step it is applied at (the what-if state is cumulative).
KNOCK_ON = {("F", 20, "slip"): {22, 24}, ("G", 2, "wrong_cut"): {3}, ("G", 2, "wrong_month"): {3}}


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
