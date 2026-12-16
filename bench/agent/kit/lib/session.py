#!/usr/bin/env python3
"""session: the benchmark's step clock. Standard library only.

  session start --session A|B|C|D --arm sheet|file [--label NAME]   create a run, print the tools and step 1
  session next                                                       submit the current step, reveal the next one
  session status                                                     where the run is

Each call logs timestamps in <run>/run.json, so per-step wall time is recorded without anyone in the loop. A submit
snapshots the step's answer and workbook into <run>/submissions/stepN/ so scoring does not depend on later edits.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
BENCH = Path(os.environ.get("CHISELKIT_BENCH", KIT.parent))
RUNS = BENCH / "runs"
DATA = KIT / "data"
NODE = os.environ.get("CHISELKIT_NODE", "NODE_PLACEHOLDER")


def now():
    t = time.time()
    return {"epoch": t, "iso": datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")}


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load(run):
    return json.loads((Path(run) / "run.json").read_text())


def save(run, state):
    tmp = Path(run) / "run.json.tmp"
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(Path(run) / "run.json")


def sessions_all():
    """Sessions A-D (plain json) and the later ones, kept in one packed file so a step's text is not casually readable ahead of time."""
    import base64
    import zlib
    out = json.loads((KIT / "lib/sessions.json").read_text())
    packed = KIT / "lib/sessions2.dat"
    if packed.exists():
        out.update(json.loads(zlib.decompress(base64.b64decode(packed.read_text()))))
    return out


def step_item(spec, n):
    item = spec["steps"][n - 1]
    return item if isinstance(item, dict) else {"text": item}


def step_text(state, n):
    spec = sessions_all()[state["session"]]
    total = len(spec["steps"])
    body = step_item(spec, n)["text"].replace("{WS}", state["workspace"])
    last = n == total
    tail = ("When your files are saved, run this to submit the step and see the next one:\n    %s/session next" % state["run"]
            if not last else
            "When your files are saved, run this to submit the final step and finish the session:\n    %s/session next" % state["run"])
    return "STEP %d OF %d\n\n%s\n\n%s" % (n, total, body, tail)


def tools_block(state):
    ws, run = state["workspace"], state["run"]
    lines = ["Session %s (%s), arm %s. Run folder: %s" % (state["session"], state["title"], state["arm"], run),
             "Workspace (inputs, and where outputs go): " + ws,
             "  inputs: " + ", ".join(sorted(state["inputs"])),
             "  save workbooks to %s/out/ and answers to %s/answers/ (both folders exist)" % (ws, ws)]
    if state["arm"] == "sheet":
        lines += ["Spreadsheet tool for this arm: %s/sheet   (run '%s/sheet help' first)" % (run, run)]
    else:
        lines += ["Spreadsheet tools for this arm: bash, python3 with openpyxl, headless LibreOffice.",
                  "  python (has openpyxl): %s" % (BENCH / "venv/bin/python"),
                  "  soffice: %s" % (BENCH / "tools/LibreOffice.app/Contents/MacOS/soffice"),
                  "  recalculation recipe: %s   (use LibreOffice profile folder %s/lo-profile)" % (KIT / "FILE-TOOLS.md", run)]
    return "\n".join(lines)


def cmd_start(args):
    sessions = sessions_all()
    if args.session not in sessions:
        sys.exit("unknown session %r (use one of %s)" % (args.session, "/".join(sessions)))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + "-%d" % os.getpid()
    name = args.label or "%s-%s-%s" % (args.session, args.arm, stamp)
    run = RUNS / name
    if run.exists():
        sys.exit("run folder already exists: %s (choose another --label)" % run)
    ws = run / "workspace"
    for d in (ws / "out", ws / "answers"):
        d.mkdir(parents=True)
    spec = sessions[args.session]
    inputs = {}
    for src, dst in spec["inputs"].items():
        shutil.copy(DATA / src, ws / dst)
        os.chmod(ws / dst, 0o444)
        inputs[dst] = sha(ws / dst)
    wrap = run / "session"
    wrap.write_text('#!/bin/sh\nexec "%s" "%s" --run "%s" "$@"\n' % (sys.executable, Path(__file__).resolve(), run))
    wrap.chmod(0o755)
    if args.arm == "sheet":
        w = run / "sheet"
        w.write_text('#!/bin/sh\nSHEET_HOME="%s" exec "%s" "%s" "$@"\n' % (run / "sheet-home", NODE, KIT / "lib/sheet.mjs"))
        w.chmod(0o755)
    t = now()
    state = {"run": str(run), "workspace": str(ws), "session": args.session, "title": spec["title"], "arm": args.arm,
             "label": name, "inputs": inputs, "started": t, "current": 1, "done": False,
             "steps": [{"n": 1, "revealed": t}]}
    save(run, state)
    print(tools_block(state))
    print("\n" + "=" * 70 + "\n")
    print(step_text(state, 1))


def snapshot(state, n):
    ws = Path(state["workspace"])
    dest = Path(state["run"]) / "submissions" / ("step%d" % n)
    dest.mkdir(parents=True, exist_ok=True)
    got = {}
    ans = ws / "answers" / ("step%d.md" % n)
    out = ws / "out" / step_item(sessions_all()[state["session"]], n).get("out", "step%d.xlsx" % n)
    for label, p in (("answer", ans), ("workbook", out)):
        if p.exists():
            shutil.copy(p, dest / p.name)
            got[label] = {"path": str(dest / p.name), "bytes": p.stat().st_size, "sha256": sha(p)}
        else:
            got[label] = None
    got["inputs_modified"] = sorted(k for k, h in state["inputs"].items()
                                    if not (ws / k).exists() or sha(ws / k) != h)
    return got


def cmd_next(args):
    state = load(args.run)
    if state["done"]:
        print("This session is already finished.")
        return
    n = state["current"]
    t = now()
    rec = state["steps"][n - 1]
    rec["submitted"] = t
    rec["wall_s"] = round(t["epoch"] - rec["revealed"]["epoch"], 3)
    rec["files"] = snapshot(state, n)
    total = len(sessions_all()[state["session"]]["steps"])
    msgs = []
    if rec["files"]["answer"] is None:
        msgs.append("note: no answer file found at %s/answers/step%d.md" % (state["workspace"], n))
    if rec["files"]["inputs_modified"]:
        msgs.append("note: input file(s) changed: " + ", ".join(rec["files"]["inputs_modified"]))
    if n >= total:
        state["done"] = True
        state["finished"] = t
        sh = Path(state["run"]) / "sheet"
        if sh.exists():
            subprocess.run([str(sh), "stop"], capture_output=True)
        save(args.run, state)
        print("\n".join(msgs + ["Step %d submitted (%.1f s). The session is finished. Thank you." % (n, rec["wall_s"])]))
        return
    state["current"] = n + 1
    state["steps"].append({"n": n + 1, "revealed": now()})
    save(args.run, state)
    print("\n".join(msgs + ["Step %d submitted (%.1f s)." % (n, rec["wall_s"]), "", step_text(state, n + 1)]))


def cmd_status(args):
    state = load(args.run)
    print(json.dumps({k: state[k] for k in ("session", "arm", "label", "current", "done")}, indent=2))
    for s in state["steps"]:
        print("step %d: revealed %s%s" % (s["n"], s["revealed"]["iso"], ", wall %.1f s" % s["wall_s"] if "wall_s" in s else " (open)"))
    if not state["done"]:
        print("\n" + step_text(state, state["current"]))


def main():
    p = argparse.ArgumentParser(prog="session")
    p.add_argument("--run", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--session", required=True)
    s.add_argument("--arm", required=True, choices=["sheet", "file"])
    s.add_argument("--label")
    sub.add_parser("next")
    sub.add_parser("status")
    args = p.parse_args()
    if args.cmd == "start":
        cmd_start(args)
        return
    if not args.run:
        sys.exit("use the per-run wrapper printed by 'session start' (<run>/session %s)" % args.cmd)
    {"next": cmd_next, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    main()
