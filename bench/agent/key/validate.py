#!/usr/bin/env python3
"""Item 7: every session and arm, a correct reference solution must pass the scorer and each deliberately wrong one must fail
exactly the step it breaks. Drives the real step clock; writes validation.md and validation.json next to the key (validation-<sessions>.md when sessions are named).
Run with the bench venv python:  python validate.py [session ...]
"""
import json
import shutil
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import benchlib as B  # noqa: E402
import refs  # noqa: E402
import scorer  # noqa: E402


def main():
    sessions = sys.argv[1:] or ["A", "B", "C", "D"]
    rows, ok_all = [], True
    for session in sessions:
        plan = [("correct", {}, True)]
        plan += [(name, variants, True) for name, variants in refs.ALTERNATIVES.get(session, [])]
        for step, names in refs.VARIANTS[session].items():
            plan += [(v, {step: v}, False) for v in names]
        knock = refs.KNOCK_ON
        for arm in ("file", "sheet"):
            for name, variants, passing in plan:
                label = "validation/%s-%s-%s" % (session, arm, name)
                shutil.rmtree(B.RUNS / label, ignore_errors=True)
                t0 = time.time()
                run = refs.run_session(session, arm, label, variants)
                run_s = time.time() - t0
                res = scorer.score_run(run)
                broken = set(variants)
                for st, v in variants.items():
                    broken |= knock.get((session, st, v), set())
                results = {r["step"]: r["pass"] for r in res["steps"]}
                expected = {s: (passing or s not in broken) for s in range(1, refs.STEPS[session] + 1)}
                good = results == expected
                ok_all &= good
                failing = [k for r in res["steps"] if not r["pass"] for k, v in r["checks"].items() if not v["pass"]]
                rows.append({"session": session, "arm": arm, "solution": name, "steps": results, "expected": expected, "as_expected": good,
                             "failed_checks": sorted(set(failing)), "seconds": round(time.time() - t0, 1), "run_seconds": round(run_s, 1)})
                print("%s %-5s %-12s run %.0fs steps=%s %s %s" % (session, arm, name, run_s, results, "OK" if good else "UNEXPECTED", sorted(set(failing))), flush=True)
    dest = B.KEY / "validation-runs"
    dest.mkdir(exist_ok=True)
    for p in sorted((B.RUNS / "validation").glob("*")):
        shutil.rmtree(dest / p.name, ignore_errors=True)
        shutil.move(str(p), str(dest / p.name))
    tag = "" if len(sys.argv) == 1 else "-" + "".join(sys.argv[1:])
    (B.KEY / ("validation%s.json" % tag)).write_text(json.dumps(rows, indent=2))
    lines = ["| Session | Arm | Solution | Step results (pass = True) | Failed checks | As expected |", "|---|---|---|---|---|---|"]
    for r in rows:
        steps = " ".join("%d:%s" % (k, "pass" if v else "FAIL") for k, v in r["steps"].items())
        lines.append("| %s | %s | %s | %s | %s | %s |" % (r["session"], r["arm"], r["solution"], steps, ", ".join(r["failed_checks"]) or "-",
                                                          "yes" if r["as_expected"] else "NO"))
    (B.KEY / ("validation%s.md" % tag)).write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
