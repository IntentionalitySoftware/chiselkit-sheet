#!/usr/bin/env python3
"""Session E: engine-only replay of the A2 and A3 edits, no agent. Key side only; run with the bench venv python.

  Sheet arm: sheet apply (2028 raw-material index x1.08, then x1.05, 2029+ held) + one sheet read of Summary!B3:B8 (EV, equity value, ..., 2028 gross margin).
  File arm:  openpyxl load + edit + save, headless LibreOffice recalculation, openpyxl read of the same cells.
Each timed phase is wall time as an agent's shell call sees it (process start included). Phases are reported separately so
nothing is hidden: the Sheet arm also pays import once, the file arm pays load and LibreOffice start on every step.
Usage: python replay.py [--runs 12] [--out replay.json]
"""
import argparse
import json
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import benchlib as B  # noqa: E402
import refs  # noqa: E402

KEYCELLS = ["Summary!B3", "Summary!B4", "Summary!B8"]


def tick():
    return time.perf_counter()


def stats(xs):
    xs = sorted(xs)
    n = len(xs)
    q = lambda p: xs[min(n - 1, int(round(p * (n - 1))))]  # noqa: E731
    return {"n": n, "median_ms": round(statistics.median(xs) * 1000, 1), "min_ms": round(xs[0] * 1000, 1),
            "p25_ms": round(q(0.25) * 1000, 1), "p75_ms": round(q(0.75) * 1000, 1), "max_ms": round(xs[-1] * 1000, 1),
            "stdev_ms": round(statistics.pstdev(xs) * 1000, 1) if n > 1 else 0.0}


def sheet_values(sheet, ref):
    r = subprocess.run([str(sheet), "read", ref, "--json"], capture_output=True, text=True, check=True)
    return [refs.decode(c) for row in json.loads(r.stdout)["values"] for c in row]


def sheet_pass(sheet, fixture, runs, expect):
    out = {"import": [], "A2": [], "A3": [], "export": [], "A2_engine": [], "A3_engine": []}
    home = Path(sheet.parent) / "sheet-home"
    for _ in range(runs):
        t = tick()
        subprocess.run([str(sheet), "import", str(fixture)], check=True, capture_output=True)
        out["import"].append(tick() - t)
        for name, pct in (("A2", 0.08), ("A3", 0.05)):
            calls = home / "calls.jsonl"
            before = len(calls.read_text().splitlines())
            t = tick()
            edits = [{"ref": "Assumptions!E5", "input": "=D5*(1+E6)*%r" % (1 + pct)},
                     {"ref": "Assumptions!F5", "input": "=D5*(1+E6)*(1+F6)"}]
            f = home / "replay-edits.json"
            f.write_text(json.dumps(edits))
            subprocess.run([str(sheet), "apply", "--file", str(f), "--diff", "0"], check=True, capture_output=True)
            ev = sheet_values(sheet, "Summary!B3:B8")
            out[name].append(tick() - t)
            new = calls.read_text().splitlines()[before:]
            out[name + "_engine"].append(sum(json.loads(x)["ms"] for x in new) / 1000)
            assert abs(ev[0] - expect[name]) <= 1e-6 * abs(expect[name]), (name, ev, expect[name])
        t = tick()
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([str(sheet), "export", str(Path(tmp) / "o.xlsx")], check=True, capture_output=True)
        out["export"].append(tick() - t)
    return out


def file_pass(fixture, runs, expect, profile):
    out = {"load": [], "A2": [], "A3": [], "A2_parts": [], "A3_parts": []}
    for _ in range(runs):
        for name, pct in (("A2", 0.08), ("A3", 0.05)):
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                t0 = tick()
                import openpyxl
                wb = openpyxl.load_workbook(fixture)
                src = openpyxl.load_workbook(fixture, data_only=True)
                t1 = tick()
                p, cur, nxt = (src["Assumptions"][c + "5"].value for c in "DEF")
                new = cur * (1 + pct)
                wb["Assumptions"]["E6"] = new / p - 1
                wb["Assumptions"]["F6"] = nxt / new - 1
                wb.save(tmp / "edited.xlsx")
                t2 = tick()
                res = B.lo_convert(tmp / "edited.xlsx", tmp / "calc", profile=profile)
                t3 = tick()
                vals = openpyxl.load_workbook(res, data_only=True)
                ev = vals["Summary"]["B3"].value
                vals["Summary"]["B4"].value, vals["Summary"]["B8"].value
                t4 = tick()
                assert abs(ev - expect[name]) <= 1e-6 * abs(expect[name]), (name, ev, expect[name])
                out[name].append(t4 - t0)
                out[name + "_parts"].append({"load": t1 - t0, "edit_save": t2 - t1, "libreoffice": t3 - t2, "read": t4 - t3})
    return out


def parts(rows):
    return {k: round(statistics.median(r[k] for r in rows) * 1000, 1) for k in rows[0]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=12)
    ap.add_argument("--out", default=str(B.KEY / "replay.json"))
    a = ap.parse_args()
    report = {"runs": a.runs, "workbooks": {}}
    for session, fx in (("A", "dcf-a.xlsx"), ("D", "dcf-d.xlsx")):
        fixture = B.KEY / "fixtures" / fx
        K = {n: json.loads((B.KEY / "keys" / ("%s-step%d.json" % (session, i))).read_text()) for n, i in (("A2", 2), ("A3", 3))}
        expect = {n: K[n]["Summary"]["B3"] for n in K}
        work = Path(tempfile.mkdtemp(prefix="replay-"))
        wrapper = refs.make_sheet_wrapper(work / "sheet-home", work / "sheet")
        # cold starts: a fresh engine process and a fresh LibreOffice profile
        t = tick()
        subprocess.run([str(wrapper), "import", str(fixture)], check=True, capture_output=True)
        cold_sheet = tick() - t
        profile = work / "lo-profile"
        t = tick()
        import openpyxl
        wb = openpyxl.load_workbook(fixture)
        wb.save(work / "cold.xlsx")
        B.lo_convert(work / "cold.xlsx", work / "cold", profile=profile)
        cold_file = tick() - t
        s = sheet_pass(wrapper, fixture, a.runs, expect)
        f = file_pass(fixture, a.runs, expect, profile)
        subprocess.run([str(wrapper), "stop"], capture_output=True)
        rec = {"formulas": sum(1 for sh in B.load_formulas(fixture).values() for v in sh.values() if B.is_formula(v)),
               "cold_first_call_ms": {"sheet_start_and_import": round(cold_sheet * 1000, 1), "file_load_save_and_first_libreoffice": round(cold_file * 1000, 1)},
               "sheet": {k: stats(v) for k, v in s.items()},
               "file": {"load_fixture": None, "A2": stats(f["A2"]), "A3": stats(f["A3"])},
               "file_phase_medians_ms": {"A2": parts(f["A2_parts"]), "A3": parts(f["A3_parts"])}}
        rec["speedup_median_apply_plus_read"] = {n: round(rec["file"][n]["median_ms"] / rec["sheet"][n]["median_ms"], 1) for n in ("A2", "A3")}
        report["workbooks"][session] = rec
        print(json.dumps({session: rec}, indent=1), flush=True)
        shutil.rmtree(work, ignore_errors=True)
    Path(a.out).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
