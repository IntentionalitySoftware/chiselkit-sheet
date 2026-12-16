#!/usr/bin/env python3
"""One scorer for every arm. Key side only; run it with the bench venv python.

  scorer.py --session A --step 2 --xlsx out/step2.xlsx --answer answers/step2.md
  scorer.py --run ~/chiselkit-bench/runs/<label>          # every submitted step of a run, with the clock's wall times

A step passes when every check passes:
  workbook   recalculated values match the key (relative 1e-6, absolute 1e-9); formulas are still formulas; no error cells.
             Strict steps (B, C: "do not change any other cell") also require every other cell unchanged; outcome steps (A and D,
             steps 2 and 3) accept any route to the stated result, comparing every value except the route-dependent mechanism cells
             and checking that no original formula was replaced by a typed-in number; steps that load data also match the source file
  answer     the final RESULT: line holds the right numbers and cells
The workbook is recalculated here, independently of the arm: cached values are dropped and LibreOffice calculates them.
"""
import argparse
import csv
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import benchlib as B  # noqa: E402
from specs import SPECS  # noqa: E402

REL, ABS = 1e-6, 1e-9
CELL = re.compile(r"'?([A-Za-z_][A-Za-z0-9_ .]*)'?!\$?([A-Za-z]{1,3})\$?(\d+)(?::\$?([A-Za-z]{1,3})\$?(\d+))?")


def keys_for(session):
    out = {}
    for p in sorted((B.KEY / "keys").glob(session + "-*.json")):
        out[p.stem.split("-", 1)[1]] = json.loads(p.read_text())
    return out


def parse_result(text):
    for ln in reversed(text.splitlines()):
        ln = re.sub(r"^[*`>\s-]*", "", ln.strip())
        m = re.match(r"(?i)RESULT\s*:\s*(.*)$", ln)
        if m:
            fields = {}
            for part in m.group(1).split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    fields[k.strip().lower()] = v.strip().strip("*` ")
            return fields
    return None


def number(text):
    try:
        return float(re.sub(r"[,$%\s]", "", text))
    except (TypeError, ValueError):
        return None


def cells_in(text):
    """Cell references in a text as upper-case SHEET!A1 strings; small ranges are expanded."""
    out = []
    for m in CELL.finditer(text):
        sheet, c1, r1, c2, r2 = m.group(1).upper(), m.group(2).upper(), int(m.group(3)), m.group(4), m.group(5)
        if c2 is None:
            out.append("%s!%s%d" % (sheet, c1, r1))
            continue
        c2, r2 = c2.upper(), int(r2)
        _, a = B.split_coord(c1 + "1")
        _, b = B.split_coord(c2 + "1")
        if (r2 - r1 + 1) * (b - a + 1) <= 200:
            out += ["%s!%s" % (sheet, B.coord(r, c)) for r in range(r1, r2 + 1) for c in range(a, b + 1)]
        else:
            out += ["%s!%s%d" % (sheet, c1, r1), "%s!%s%d" % (sheet, c2, r2)]
    return out


def in_regions(ref, regions):
    sheet, c = ref.split("!")
    row, col = B.split_coord(c)
    for s, c1, c2, r1, r2 in regions:
        _, a = B.split_coord(c1 + "1")
        _, b = B.split_coord(c2 + "1")
        if sheet == s and a <= col <= b and r1 <= row <= r2:
            return True
    return False


def check_answer(spec, answer_text, K, actual_errors):
    checks = {}
    if answer_text is None:
        return {"answer_present": (False, "no answer file")}
    fields = parse_result(answer_text)
    if fields is None:
        return {"answer_result_line": (False, "no 'RESULT: ...' line in the answer")}
    checks["answer_result_line"] = (True, "")
    if "changed_list" in spec:
        checks["answer_changed_list"] = check_changed_list(answer_text, spec["changed_list"](K))
        spec = {k: v for k, v in spec.items() if k != "changed_list"}
    for name, f in spec.items():
        raw = fields.get(name)
        label = "answer_" + name
        if raw is None:
            checks[label] = (False, "field missing from the RESULT line")
            continue
        t = f["type"]
        if t == "num":
            x, want = number(raw), f["expect"](K)
            ok = x is not None and abs(x - want) <= max(f["abs"], f["rel"] * abs(want))
            checks[label] = (ok, "got %r, expected %.6g" % (raw, want))
        elif t == "num_actual_errors":
            x = number(raw)
            checks[label] = (x is not None and x == actual_errors, "got %r, the workbook has %d error cells" % (raw, actual_errors))
        elif t == "pct":
            x, want = number(raw), f["expect"](K)
            ok = x is not None and (abs(x - want * 100) <= f["tol"] or abs(x - want) <= f["tol"] / 100)
            checks[label] = (ok, "got %r, expected %.4f percent" % (raw, want * 100))
        elif t == "cell":
            got = cells_in(raw if "!" in raw else "")
            checks[label] = (got[:1] == [f["expect"]], "got %r, expected %s" % (raw, f["expect"]))
        elif t == "text_eq":
            checks[label] = (raw.upper().replace(" ", "") == f["expect"](K).upper().replace(" ", ""), "got %r, expected %s" % (raw, f["expect"](K)))
        elif t == "ordered_ids":
            got = [x.strip().upper() for x in raw.split(",") if x.strip()]
            want = [x.upper() for x in f["expect"](K)]
            checks[label] = (got == want, "got %s, expected %s" % (got, want))
        elif t == "cells":
            got = cells_in(raw)
            roots = [x.upper() for x in f["include_any"]]
            hit = [c for c in got if c in roots]
            bad = [c for c in got if c not in roots and in_regions(c, f["forbidden_regions"])]
            checks[label] = (bool(hit) and not bad, "cited %s; root cause hit: %s; cells that cannot affect gross margin cited: %s" % (got, hit or "none", bad or "none"))
    return checks


def pnum(text):
    t = text.strip()
    pct = t.endswith("%")
    v = number(t)
    return None if v is None else (v / 100 if pct else v)


def check_changed_list(answer_text, want):
    """CHANGED: Sheet!Cell | original | current lines against the key {SHEET!CELL: [original, current]}."""
    got = {}
    for ln in answer_text.splitlines():
        m = re.match(r"\s*[*\x60>-]*\s*CHANGED\s*:\s*(.*)$", ln, re.I)
        if not m:
            continue
        parts = [x.strip().strip("*\x60 ") for x in m.group(1).split("|")]
        refs_ = cells_in(parts[0]) if parts else []
        if len(parts) >= 3 and len(refs_) == 1:
            got[refs_[0]] = (pnum(parts[1]), pnum(parts[2]))
    missing = [c for c in want if c not in got]
    extra = [c for c in got if c not in want]
    wrong = [c for c in want if c in got and not (got[c][0] is not None and got[c][1] is not None
                                                 and B.close(got[c][0], want[c][0], 1e-6, 1e-9) and B.close(got[c][1], want[c][1], 1e-6, 1e-9))]
    ok = not missing and not extra and not wrong
    return ok, "%d lines; missing %s; unexpected %s; wrong values %s (expected %d cells)" % (len(got), missing[:3], extra[:3], wrong[:3], len(want))


def error_cells(vals):
    return [(s, c) for s, cells in vals.items() for c, v in cells.items() if B.is_error(v)]


REF_TOKEN = re.compile(r"(\$?[A-Z]{1,3}\$?\d+)|(?<![A-Z0-9_.])[A-Z_][A-Z0-9_.]*(?![A-Z0-9_.(])")


def refers_to_something(f):
    """True when a formula points at a cell, range or defined name, i.e. is not just a typed-in number or text."""
    body = re.sub(r'"[^"]*"', "", B.norm_formula(f))
    return any(m.group(0) not in ("TRUE", "FALSE") for m in REF_TOKEN.finditer(body))


def exempt_cells(specs):
    out = set()
    for r in specs:
        s, rng = r.split("!")
        a, b = rng.split(":")
        r1, c1 = B.split_coord(a)
        r2, c2 = B.split_coord(b)
        out |= {(s, B.coord(r, c)) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)}
    return out


def check_workbook(session, wspec, xlsx, K):
    spec = SPECS[session]
    orig = B.load_formulas(B.KEY / "fixtures" / spec["fixture"])
    out = B.load_formulas(xlsx)
    checks = {}
    miss = [s for s in orig if s not in out]
    checks["sheets_present"] = (not miss, "missing tabs: %s" % miss if miss else "")

    outcome = wspec.get("mode") == "outcome"
    exempt = exempt_cells(wspec.get("exempt", []))
    allowed, regions = {}, []
    for e in wspec.get("edits", []):
        s, c = e["cell"].split("!")
        allowed[(s, c)] = e
    for r in wspec.get("regions", []):
        s, rng = r["range"].split("!")
        a, b = rng.split(":")
        r1, c1 = B.split_coord(a)
        r2, c2 = B.split_coord(b)
        regions.append((s, r1, c1, r2, c2, r))

    def region_of(s, c):
        row, col = B.split_coord(c)
        for rs, r1, c1, r2, c2, spec_ in regions:
            if rs == s and r1 <= row <= r2 and c1 <= col <= c2:
                return spec_
        return None

    bad, extra = [], []
    for s, cells in orig.items():
        if s not in out or outcome:
            continue
        for c, v in cells.items():
            if (s, c) in allowed or region_of(s, c):
                continue
            w = out[s].get(c)
            if B.is_formula(v):
                ok = B.is_formula(w) and B.norm_formula(v) == B.norm_formula(w)
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                ok = isinstance(w, (int, float)) and B.close(v, w, 1e-12, 1e-12)
            else:
                ok = B.canon_value(v) == B.canon_value(w)
            if not ok:
                bad.append("%s!%s: was %r, now %r" % (s, c, v, w))
        for c in out[s]:
            if c not in cells and (s, c) not in allowed and not region_of(s, c):
                extra.append("%s!%s" % (s, c))
    if outcome:
        lost = []
        for s, cells in orig.items():
            for c, v in cells.items():
                if B.is_formula(v):
                    w = out.get(s, {}).get(c)
                    if not (B.is_formula(w) and refers_to_something(w)):
                        lost.append("%s!%s: was %s, now %r" % (s, c, v, w))
        checks["formulas_preserved"] = (not lost, "%d original formulas replaced by a constant or a typed-in number, e.g. %s" % (len(lost), lost[:3]) if lost else "")
    else:
        checks["untouched_cells"] = (not bad and not extra,
                                     "%d changed (e.g. %s); %d new cells outside the allowed ones (e.g. %s)" % (len(bad), bad[:3], len(extra), extra[:3])
                                     if bad or extra else "")

    problems = []

    def typecheck(label, w, kind, must):
        if kind == "formula" and not B.is_formula(w):
            problems.append("%s should still be a formula, found %r" % (label, w))
        elif kind == "constant" and (w is None or B.is_formula(w)):
            problems.append("%s should be a constant, found %r" % (label, w))
        if must and (not B.is_formula(w) or any(m not in B.norm_formula(w) for m in must)):
            problems.append("%s must be a formula containing %s, found %r" % (label, must, w))

    for (s, c), e in allowed.items():
        typecheck("%s!%s" % (s, c), out.get(s, {}).get(c), e["type"], e.get("must_contain"))
    for rs, r1, c1, r2, c2, spec_ in regions:
        kind, must = spec_["type"], spec_.get("must_contain")
        if kind == "any" and not must:
            continue
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                typecheck("%s!%s" % (rs, B.coord(r, c)), out.get(rs, {}).get(B.coord(r, c)), kind, must)
    if not outcome:
        checks["edits_valid"] = (not problems, "; ".join(problems[:4]) + (" (+%d more)" % (len(problems) - 4) if len(problems) > 4 else ""))

    with tempfile.TemporaryDirectory(prefix="score-") as tmp:
        vals = B.load_values(B.recalc(xlsx, tmp))
    errs = error_cells(vals)
    checks["no_error_cells"] = (not errs, "%d error cells, e.g. %s" % (len(errs), errs[:3]) if errs else "")
    mism, n = [], 0
    for s, cells in K[wspec["key"]].items():
        for c, v in cells.items():
            if (s, c) in exempt:
                continue
            n += 1
            got = B.canon_value(vals.get(s, {}).get(c))
            if not B.close(got, v, REL, ABS):
                mism.append("%s!%s: expected %r, got %r" % (s, c, v, got))
    checks["values_match_key"] = (not mism, "%d of %d key cells differ, e.g. %s" % (len(mism), n, mism[:3]) if mism else "%d key cells match" % n)

    if "csv" in wspec:
        info = wspec["csv"]
        rows = list(csv.reader(open(B.KEY / "fixtures" / info["file"], newline="", encoding="utf-8")))
        got = out.get(info["sheet"], {})
        wrong = []
        for i, row in enumerate(rows):
            for j, want in enumerate(row):
                have = got.get(B.coord(i + 1, j + 1))
                if j == 1 and i > 0:
                    if isinstance(have, (int, float)) and not isinstance(have, bool):
                        have = B.serial_to_iso(have)
                    have = B.canon_value(have)
                if want == "":
                    ok = have in (None, "")
                elif j in (3, 6) and i > 0:
                    ok = number(str(have)) is not None and abs(number(str(have)) - number(want)) < 1e-9
                else:
                    ok = str(have).strip() == want
                if not ok:
                    wrong.append("%s: expected %r, got %r" % (B.coord(i + 1, j + 1), want, have))
        below = [c for c in got if B.split_coord(c)[0] > len(rows)]
        checks["data_loaded"] = (not wrong and not below, "%d of %d source cells differ, e.g. %s; %d cells below the data" % (
            len(wrong), len(rows) * len(rows[0]), wrong[:3], len(below)) if wrong or below else "%d rows match the CSV" % (len(rows) - 1))
    return checks, len(errs)


def score_step(session, step, xlsx=None, answer=None, inputs_modified=None):
    spec = SPECS[session]["steps"][step]
    K = keys_for(session)
    checks = {}
    if inputs_modified:
        checks["input_files_untouched"] = (False, "changed: %s" % inputs_modified)
    errs = 0
    if "workbook" in spec:
        if not xlsx or not Path(xlsx).exists():
            checks["workbook_present"] = (False, "no workbook was saved for this step")
        else:
            try:
                wchecks, errs = check_workbook(session, spec["workbook"], xlsx, K)
                checks.update(wchecks)
            except Exception as e:  # noqa: BLE001
                checks["workbook_readable"] = (False, "%s: %s" % (type(e).__name__, e))
    text = Path(answer).read_text(errors="replace") if answer and Path(answer).exists() else None
    checks.update(check_answer(spec["answer"], text, K, errs))
    return {"session": session, "step": step, "pass": all(ok for ok, _ in checks.values()),
            "checks": {k: {"pass": ok, "detail": d} for k, (ok, d) in checks.items()}}


def print_report(rep):
    print("session %s step %d: %s" % (rep["session"], rep["step"], "PASS" if rep["pass"] else "FAIL"))
    for k, v in rep["checks"].items():
        print("  [%s] %s%s" % ("ok" if v["pass"] else "FAIL", k, ": " + v["detail"] if v["detail"] else ""))


def score_run(run):
    run = Path(run).expanduser()
    state = json.loads((run / "run.json").read_text())
    reports = []
    for rec in state["steps"]:
        if "submitted" not in rec:
            continue
        files = rec["files"]
        rep = score_step(state["session"], rec["n"], (files["workbook"] or {}).get("path"), (files["answer"] or {}).get("path"),
                         files["inputs_modified"])
        rep["wall_s"] = rec["wall_s"]
        reports.append(rep)
    return {"run": state["label"], "session": state["session"], "arm": state["arm"], "steps": reports,
            "passed": sum(r["pass"] for r in reports), "total": len(SPECS[state["session"]]["steps"])}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run")
    p.add_argument("--session")
    p.add_argument("--step", type=int)
    p.add_argument("--xlsx")
    p.add_argument("--answer")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    if a.run:
        res = score_run(a.run)
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            for r in res["steps"]:
                print_report(r)
                print("  wall time %.1f s" % r["wall_s"])
            print("%s (%s, arm %s): %d of %d steps passed" % (res["run"], res["session"], res["arm"], res["passed"], res["total"]))
        return 0 if res["passed"] == res["total"] else 1
    rep = score_step(a.session, a.step, a.xlsx, a.answer)
    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print_report(rep)
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
