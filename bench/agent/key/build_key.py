#!/usr/bin/env python3
"""Build the answer key and the engine agreement table. Key side only; run with the bench venv python.

For every session and step the correct file-arm reference (openpyxl + LibreOffice) writes a workbook; LibreOffice's
recalculation of it is the key (keys/<session>-<step>.json). The correct Sheet-arm reference then writes the same step through
the sheet command and its values (Sheet's own, and LibreOffice's recalculation of its export) must equal the key. Disagreement
beyond 1e-9 relative stops the build: the fixture has to change.
"""
import json
import shutil
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import benchlib as B  # noqa: E402
import refs  # noqa: E402
import scorer  # noqa: E402
from specs import SPECS  # noqa: E402

TOL = 1e-9
INPUTS = {"A": {"dcf-a.xlsx": "model.xlsx"}, "D": {"dcf-d.xlsx": "model.xlsx"}, "B": {"budget.xlsx": "budget.xlsx"},
          "C": {"transactions.csv": "transactions.csv", "summary-template.xlsx": "summary-template.xlsx"}}


def stage(session, arm):
    root = B.BENCH / "work" / "keybuild" / ("%s-%s" % (session, arm))
    shutil.rmtree(root, ignore_errors=True)
    ws = root / "workspace"
    (ws / "out").mkdir(parents=True)
    (ws / "answers").mkdir()
    for src, dst in INPUTS[session].items():
        shutil.copy(B.KEY / "fixtures" / src, ws / dst)
    return root, ws


def grid_json(path, work):
    vals = B.load_values(B.recalc(path, work))
    return {s: {c: B.canon_value(v) for c, v in cells.items()} for s, cells in vals.items()}


def compare(key, got):
    n = bad = 0
    worst = 0.0
    for s, cells in key.items():
        for c, v in cells.items():
            n += 1
            w = B.canon_value(got.get(s, {}).get(c))
            if isinstance(v, (int, float)) and isinstance(w, (int, float)) and not isinstance(v, bool):
                rel = abs(v - w) / max(abs(v), abs(w), 1e-300) if abs(v - w) > 1e-12 else 0.0
                worst = max(worst, rel)
                if rel > TOL:
                    bad += 1
            elif v != w:
                bad += 1
    return n, bad, worst


def main():
    (B.KEY / "keys").mkdir(exist_ok=True)
    agreement = {}
    for session in ("A", "D", "B", "C"):
        spec = SPECS[session]
        root, ws = stage(session, "file")
        eng = refs.make_engine("file", session, root, root / "work")
        keys = {}
        if session in ("A", "D"):
            keys["step1"] = grid_json(B.KEY / "fixtures" / spec["fixture"], root / "orig")
        for step in range(1, refs.STEPS[session] + 1):
            refs.SOLVERS[session](eng, "file", step, ws, None, refs.ERROR_RANGES)
            out = ws / "out" / ("step%d.xlsx" % step)
            if out.exists():
                keys["step%d" % step] = grid_json(out, root / ("k%d" % step))
        if session == "B":
            ref = grid_json(B.KEY / "fixtures" / "budget-repaired.xlsx", root / "repaired")
            n, bad, worst = compare(ref, keys["step1"])
            assert bad == 0, "independent repaired book disagrees with the fix: %d cells" % bad
        if session == "C":
            # the totals LibreOffice computes must equal a plain Python aggregation of the CSV
            import csv
            tot = {}
            for r in list(csv.reader(open(B.KEY / "fixtures" / "transactions.csv")))[1:]:
                tot[(r[4], r[2])] = tot.get((r[4], r[2]), 0.0) + float(r[6])
            sm = keys["step1"]["Summary"]
            for k, cat in enumerate(refs.CATS):
                for i, m in enumerate(refs.MONTHS):
                    v = sm.get("%s%d" % (chr(ord("B") + i), 4 + k), 0)
                    assert abs(v - tot.get((cat, m), 0.0)) < 1e-6, (cat, m, v)
            keys["step1"] = {"Summary": keys["step1"]["Summary"]}
        for step_no, step_spec in spec["steps"].items():
            w = step_spec.get("workbook")
            if w:
                for e in w.get("edits", []):
                    if e["type"] == "any":
                        sh, c = e["cell"].split("!")
                        keys[w["key"]].get(sh, {}).pop(c, None)
                for sh, c in scorer.exempt_cells(w.get("exempt", [])):
                    keys[w["key"]].get(sh, {}).pop(c, None)
        for name, grid in keys.items():
            (B.KEY / "keys" / ("%s-%s.json" % (session, name))).write_text(json.dumps(grid))

        # the Sheet arm must land on the same values
        root2, ws2 = stage(session, "sheet")
        seng = refs.make_engine("sheet", session, root2, root2 / "work")
        for step in range(1, refs.STEPS[session] + 1):
            refs.SOLVERS[session](seng, "sheet", step, ws2, None, refs.ERROR_RANGES)
            out = ws2 / "out" / ("step%d.xlsx" % step)
            if not out.exists():
                continue
            key = keys["step%d" % step]
            own = {s: {c: B.canon_value(v) for c, v in cells.items()} for s, cells in B.load_values(out).items()}
            n1, b1, w1 = compare(key, own)
            n2, b2, w2 = compare(key, grid_json(out, root2 / ("k%d" % step)))
            agreement["%s step %d" % (session, step)] = {
                "key_cells": n1, "sheet_cached_vs_key_bad": b1, "sheet_cached_worst_rel": w1,
                "libreoffice_recalc_of_sheet_export_vs_key_bad": b2, "libreoffice_worst_rel": w2}
            print("%s step %d: %d key cells; Sheet own values: %d differ (worst rel %.2e); LibreOffice on Sheet export: %d differ (worst rel %.2e)"
                  % (session, step, n1, b1, w1, b2, w2))
            assert b1 == 0 and b2 == 0, "Sheet and LibreOffice disagree on %s step %d" % (session, step)
    (B.KEY / "keys" / "agreement.json").write_text(json.dumps(agreement, indent=2))
    print("key built")


if __name__ == "__main__":
    main()
