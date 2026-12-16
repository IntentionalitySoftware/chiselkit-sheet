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
import fspec  # noqa: E402
import refs  # noqa: E402
import scorer  # noqa: E402
from specs import SPECS  # noqa: E402

TOL = 1e-9
INPUTS = {"A": {"dcf-a.xlsx": "model.xlsx"}, "D": {"dcf-d.xlsx": "model.xlsx"}, "B": {"budget.xlsx": "budget.xlsx"},
          "C": {"transactions.csv": "transactions.csv", "summary-template.xlsx": "summary-template.xlsx"},
          "F": {"dcf-d.xlsx": "model.xlsx"}, "G": {"network.xlsx": "network.xlsx"}}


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


def python_freight(fixture):
    """The freight model recomputed in plain Python from its input cells: month totals, lane totals for September."""
    import openpyxl
    wb = openpyxl.load_workbook(fixture)
    ra, la, sh = wb["Rates"], wb["Lanes"], wb["Shipments"]
    sur = {m: ra["C%d" % (4 + m)].value for m in range(1, 13)}
    mult = {"A": ra["G5"].value, "B": ra["G6"].value, "C": ra["G7"].value}
    lane = {la["A%d" % r].value: (la["D%d" % r].value, la["E%d" % r].value) for r in range(5, 605)}
    tonnes, cost, sept = {}, {}, {}
    for r in range(5, sh.max_row + 1):
        m = sh["B%d" % r].value
        if m is None:
            continue
        dist, rate = lane[sh["C%d" % r].value]
        k = sh["D%d" % r].value * dist * rate * mult[sh["E%d" % r].value]
        total = k * (1 + sur[m]) + sh["G%d" % r].value * ra["G10"].value + sh["H%d" % r].value * ra["G11"].value
        tonnes[m] = tonnes.get(m, 0.0) + sh["D%d" % r].value
        cost[m] = cost.get(m, 0.0) + total
        if m == 9:
            sept[sh["C%d" % r].value] = sept.get(sh["C%d" % r].value, 0.0) + total
    return tonnes, cost, sept


def build_g_lanes(step1):
    tonnes, cost, sept = python_freight(B.KEY / "fixtures" / "network.xlsx")
    sm = step1["Summary"]
    for m in range(1, 13):
        for col, want in (("D", cost[m]), ("C", tonnes[m]), ("E", cost[m] / tonnes[m])):
            got = sm["%s%d" % (col, 4 + m)]
            assert abs(got - want) <= 1e-9 * abs(want), ("Summary", col, m, got, want)
    ranked = sorted(sept.items(), key=lambda t: -t[1])
    gap = (ranked[2][1] - ranked[3][1]) / ranked[2][1]
    assert gap > 1e-3, "lanes 3 and 4 nearly tie in September: %r" % ranked[:5]
    assert (ranked[0][1] - ranked[1][1]) > 1 and (ranked[1][1] - ranked[2][1]) > 1, ranked[:4]
    return {"top3": [x for x, _ in ranked[:3]], "top5": ranked[:5], "gap_3_4": gap}


def build_f(agreement):
    """Session F key: the cumulative states by LibreOffice, then the history answers computed independently of the reference solvers."""
    import openpyxl
    model = B.KEY / "fixtures" / "dcf-d.xlsx"
    wb = openpyxl.load_workbook(model)
    orig_vals = {}
    for sh in wb:
        for row in sh.iter_rows():
            for c in row:
                if isinstance(c.value, (int, float)) and not isinstance(c.value, bool):
                    orig_vals["%s!%s" % (sh.title, c.coordinate)] = c.value
    for i, (_, edits) in enumerate(fspec.WHATIFS, start=1):
        for e in edits:
            assert e["cell"] in orig_vals, (i, e)
    work = B.BENCH / "work" / "keybuild" / "F-key"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    state = dict(orig_vals)
    applied, evs = [], {}

    def calc(wb_, tag):
        p = work / (tag + ".xlsx")
        wb_.save(p)
        vals = B.load_values(B.lo_convert(p, work / ("lo-" + tag)))
        return p, [vals["Summary"][c] for c in ("B3", "B4", "B5")], vals

    base = [B.load_values(model)["Summary"][c] for c in ("B3", "B4", "B5")]
    cur = openpyxl.load_workbook(model)
    for i, (_, edits) in enumerate(fspec.WHATIFS, start=1):
        step = {}
        for e in edits:
            ref = e["cell"]
            step[ref] = e["set"] if "set" in e else state[ref] * e["mul"] if "mul" in e else state[ref] + e["add"]
        for ref, v in step.items():
            assert v != state[ref], "step %d does not change %s" % (i, ref)
            state[ref] = v
            sh, c = ref.split("!")
            cur[sh][c] = v
        applied.append(step)
        p, res, vals = calc(cur, "s%d" % i)
        evs[str(i)] = {"ev": res[0], "eq": res[1], "eps": res[2]}
        if i == fspec.RESTORE:
            restored = {s: {c: B.canon_value(v) for c, v in cells.items()} for s, cells in vals.items()}
    seq = [base[0]] + [evs[str(i)]["ev"] for i in range(1, fspec.N_WHATIF + 1)]
    moves = sorted(((abs(seq[i] - seq[i - 1]), i, seq[i] - seq[i - 1]) for i in range(1, len(seq))), reverse=True)
    assert moves[0][0] > 1.1 * moves[1][0], "no clear biggest step: %r" % moves[:3]
    most = {"step": moves[0][1], "change": moves[0][2], "top3": moves[:3]}
    later = {r for st in applied[fspec.WITHOUT:] for r in st}
    assert not later & set(applied[fspec.WITHOUT - 1]), "a later step touches a cell step %d changed" % fspec.WITHOUT
    wo = openpyxl.load_workbook(model)
    for i, st in enumerate(applied, start=1):
        if i != fspec.WITHOUT:
            for ref, v in st.items():
                sh, c = ref.split("!")
                wo[sh][c] = v
    _, res, _ = calc(wo, "without")
    without = {"ev": res[0], "eq": res[1], "eps": res[2]}
    changed = {r.upper(): [orig_vals[r], v] for r, v in state.items() if v != orig_vals[r]}
    out = {"evs": evs, "without": without, "changed": changed, "most": most, "restored": restored, "base": base}
    for name, val in out.items():
        (B.KEY / "keys" / ("F-%s.json" % name)).write_text(json.dumps(val))
    print("F key: %d changed inputs; biggest mover step %d (%.1f); EV %.1f -> %.1f; without step %d: %.1f"
          % (len(changed), most["step"], most["change"], base[0], evs[str(fspec.N_WHATIF)]["ev"], fspec.WITHOUT, without["ev"]))

    # the Sheet arm's reference must land on the same numbers
    root2, ws2 = stage("F", "sheet")
    seng = refs.make_engine("sheet", "F", root2, root2 / "work")
    worst = 0.0
    bad = 0
    for step in range(1, fspec.N_STEPS + 1):
        refs.SOLVERS["F"](seng, "sheet", step, ws2, None, None)
        fields = scorer.parse_result((ws2 / "answers" / ("step%d.md" % step)).read_text())
        if step <= fspec.N_WHATIF or step in (fspec.N_WHATIF + 1, fspec.N_WHATIF + 4, fspec.N_STEPS):
            want = {fspec.N_WHATIF + 1: evs[str(fspec.BACK_TO)], fspec.N_WHATIF + 4: without, fspec.N_STEPS: evs[str(fspec.RESTORE)]}.get(step, evs.get(str(step)))
            for k, kk in (("enterprise_value", "ev"), ("equity_value", "eq"), ("equity_per_share", "eps")):
                got = float(fields[k])
                rel = abs(got - want[kk]) / abs(want[kk])
                worst = max(worst, rel)
                bad += rel > TOL
    own = {s: {c: B.canon_value(v) for c, v in cells.items()} for s, cells in B.load_values(ws2 / "out" / "restored.xlsx").items()}
    n1, b1, w1 = compare(restored, own)
    n2, b2, w2 = compare(restored, grid_json(ws2 / "out" / "restored.xlsx", root2 / "krestored"))
    agreement["F"] = {"valuation_numbers_over_25_steps_bad": bad, "valuation_worst_rel": worst, "restored_key_cells": n1,
                      "sheet_cached_vs_key_bad": b1, "sheet_cached_worst_rel": w1,
                      "libreoffice_recalc_of_sheet_export_vs_key_bad": b2, "libreoffice_worst_rel": w2}
    print("F: Sheet vs key on valuation numbers: %d beyond %.0e (worst rel %.2e); restored workbook: %d cells, Sheet own %d differ, LibreOffice on export %d differ"
          % (bad, TOL, worst, n1, b1, b2))
    assert bad == 0 and b1 == 0 and b2 == 0, "Sheet and LibreOffice disagree on session F"
    # and the file reference's history answers must equal the key built above
    root, ws = stage("F", "file")
    eng = refs.make_engine("file", "F", root, root / "work")
    for step in range(1, fspec.N_STEPS + 1):
        refs.SOLVERS["F"](eng, "file", step, ws, None, None)
    for step in range(1, fspec.N_STEPS + 1):
        rep = scorer.score_step("F", step, ws / "out" / "restored.xlsx" if step == fspec.N_STEPS else None,
                                ws / "answers" / ("step%d.md" % step))
        assert rep["pass"], rep


def main(sessions=None):
    (B.KEY / "keys").mkdir(exist_ok=True)
    agreement_path = B.KEY / "keys" / "agreement.json"
    agreement = json.loads(agreement_path.read_text()) if agreement_path.exists() else {}
    sessions = sessions or ["A", "D", "B", "C", "F", "G"]
    for session in sessions:
        if session == "F":
            build_f(agreement)
            agreement_path.write_text(json.dumps(agreement, indent=2))
            continue
        spec = SPECS[session]
        root, ws = stage(session, "file")
        eng = refs.make_engine("file", session, root, root / "work")
        keys = {}
        if session in ("A", "D"):
            keys["step1"] = grid_json(B.KEY / "fixtures" / spec["fixture"], root / "orig")
        if session == "G":
            keys["step1"] = {"Summary": grid_json(B.KEY / "fixtures" / spec["fixture"], root / "orig")["Summary"]}
            lanes = build_g_lanes(keys["step1"])
            (B.KEY / "keys" / "G-lanes.json").write_text(json.dumps(lanes))
            print("G lanes: top3 %s, gap between 3rd and 4th %.3f%%" % (lanes["top3"], lanes["gap_3_4"] * 100))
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
        agreement_path.write_text(json.dumps(agreement, indent=2))
    print("key built")


if __name__ == "__main__":
    main(sys.argv[1:] or None)
