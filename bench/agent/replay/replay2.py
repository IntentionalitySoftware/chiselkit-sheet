#!/usr/bin/env python3
"""Engine-only numbers for sessions F and G, no agent. Key side only; run with the bench venv python.

  F: the reference solution's 25 steps through each arm's tools (clock-free), timed per step: Sheet = sheet import (cold engine start)
     + apply/read calls, file = openpyxl load/edit/save + headless LibreOffice recalculation per step. Steps 1-20 (what-ifs) and 21-25
     (history) are summed separately.
  G: the largest supported workbook, phase by phase. Sheet: import (engine start + load), one edit + recalculation + read, export.
     File: openpyxl load, edit + save, LibreOffice recalculation + load of the result.
Each timed phase is wall time as a shell call sees it, process start included. Usage: python replay2.py [--runs 10] [--out replay2.json]
"""
import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import benchlib as B  # noqa: E402
import fspec  # noqa: E402
import refs  # noqa: E402


def tick():
    return time.perf_counter()


def stats(xs):
    xs = sorted(xs)
    n = len(xs)
    return {"n": n, "median_s": round(statistics.median(xs), 3), "min_s": round(xs[0], 3), "max_s": round(xs[-1], 3),
            "stdev_s": round(statistics.pstdev(xs), 3) if n > 1 else 0.0}


def stage(arm, session, base):
    ws = base / "workspace"
    (ws / "out").mkdir(parents=True)
    (ws / "answers").mkdir()
    src = {"F": ("dcf-d.xlsx", "model.xlsx"), "G": ("network.xlsx", "network.xlsx")}[session]
    shutil.copy(B.KEY / "fixtures" / src[0], ws / src[1])
    eng = refs.make_engine(arm, session, base, base / "work")
    return ws, eng


def f_run(arm):
    base = Path(tempfile.mkdtemp(prefix="replay2-f-"))
    ws, eng = stage(arm, "F", base)
    steps = []
    for s in range(1, fspec.N_STEPS + 1):
        t = tick()
        refs.SOLVERS["F"](eng, arm, s, ws, None, None)
        steps.append(tick() - t)
    if arm == "sheet":
        subprocess.run([str(base / "sheet"), "stop"], capture_output=True)
    shutil.rmtree(base, ignore_errors=True)
    return steps


def g_sheet():
    base = Path(tempfile.mkdtemp(prefix="replay2-g-"))
    ws, eng = stage("sheet", "G", base)
    out = {}
    t = tick()
    eng.run("import", ws / "network.xlsx")
    out["import_cold"] = tick() - t
    t = tick()
    eng.run("read", "Summary!D17", "--json")
    out["first_read"] = tick() - t
    t = tick()
    eng.run("apply", "Rates!C13=0.18", "--diff", 0)
    out["edit_recalc"] = tick() - t
    t = tick()
    eng.run("read", "Summary!D13:E17", "--json")
    out["read_after_edit"] = tick() - t
    t = tick()
    eng.run("export", ws / "out" / "step2.xlsx")
    out["export"] = tick() - t
    out["export_bytes"] = (ws / "out" / "step2.xlsx").stat().st_size
    calls = [json.loads(x) for x in (base / "sheet-home" / "calls.jsonl").read_text().splitlines()]
    out["engine_ms"] = [[c["method"], c["ms"], c.get("engineMs")] for c in calls]
    subprocess.run([str(base / "sheet"), "stop"], capture_output=True)
    shutil.rmtree(base, ignore_errors=True)
    return out


def g_file():
    import openpyxl
    base = Path(tempfile.mkdtemp(prefix="replay2-g-"))
    ws, eng = stage("file", "G", base)
    out = {}
    t = tick()
    wb = openpyxl.load_workbook(ws / "network.xlsx")
    out["load_formulas"] = tick() - t
    t = tick()
    wb["Rates"]["C13"] = 0.18
    wb.save(base / "edited.xlsx")
    out["edit_save"] = tick() - t
    t = tick()
    res = B.lo_convert(base / "edited.xlsx", base / "calc", profile=base / "lo-profile")
    out["libreoffice_recalc"] = tick() - t
    t = tick()
    v = openpyxl.load_workbook(res, data_only=True)
    v["Summary"]["D17"].value
    out["read_result"] = tick() - t
    out["edit_to_answer"] = out["edit_save"] + out["libreoffice_recalc"] + out["read_result"]
    shutil.copy(res, ws / "out" / "step2.xlsx")
    shutil.rmtree(base, ignore_errors=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--out", default=str(B.KEY / "replay2.json"))
    a = ap.parse_args()
    n = fspec.N_WHATIF
    rep = {"runs": a.runs, "F": {}, "G": {}}
    for arm in ("sheet", "file"):
        rows = [f_run(arm) for _ in range(a.runs)]
        rep["F"][arm] = {"whatifs_1_20_total": stats([sum(r[:n]) for r in rows]), "history_21_25_total": stats([sum(r[n:]) for r in rows]),
                         "all_25_total": stats([sum(r) for r in rows]), "per_whatif_step": stats([x for r in rows for x in r[:n]]),
                         "step1_cold": stats([r[0] for r in rows]), "per_step_median_s": [round(statistics.median(r[i] for r in rows), 3) for i in range(len(rows[0]))]}
        print("F", arm, json.dumps(rep["F"][arm]["all_25_total"]), flush=True)
    s_rows = [g_sheet() for _ in range(a.runs)]
    f_rows = [g_file() for _ in range(a.runs)]
    rep["G"]["sheet"] = {k: stats([r[k] for r in s_rows]) for k in s_rows[0] if k not in ("engine_ms", "export_bytes")}
    rep["G"]["sheet"]["export_bytes"] = s_rows[0]["export_bytes"]
    rep["G"]["sheet"]["engine_ms_last_run"] = s_rows[-1]["engine_ms"]
    rep["G"]["file"] = {k: stats([r[k] for r in f_rows]) for k in f_rows[0]}
    print(json.dumps(rep["G"], indent=1))
    Path(a.out).write_text(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
