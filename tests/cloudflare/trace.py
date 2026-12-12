"""Join driver marks with product M7 lines from `wrangler tail`, check rows, run everystate conform.

usage: python3 trace.py WORKERS_LOGS_JSON -- BOOK [BOOK...]  (from logs.py dump)
"""
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import cf
import tail as T

ROOT = Path(__file__).resolve().parents[2]
EVERYSTATE = str(cf.WORK / "node_modules/.bin/everystate")


def product_logs(path):
    """cf-ray -> list of [(ts, seq, line)] from saved Workers Logs M7 events."""
    by_ray = defaultdict(list)
    for e in json.loads(Path(path).read_text()):
        md = e["$metadata"]
        msg = md.get("message", "")
        if msg.startswith("M7 "):
            by_ray[md["rayId"]].append((e["timestamp"], int(md["id"][10:]), md["requestId"], msg))
    return by_ray


def product(tails):
    """cf-ray -> DO invocation summary (one per ray; duplicates would be an error)."""
    by_ray = defaultdict(list)
    for path in tails:
        for e in T.events(path):
            s = T.summary(e)
            if s["model"] == "durableObject" and not s["inspect"]:
                by_ray[s["ray"]].append(s)
    return by_ray


def m7(inv):
    out = []
    for ts, line in inv["logs"]:
        if line.startswith("M7 "):
            out.append((ts, json.loads(line[3:])))
    return out


def assemble(session, by_ray):
    """Ordered trace from Workers Logs. Within a group, lines are ordered by timestamp and,
    within one invocation, by its log sequence. Equal timestamps across invocations are
    reported as ambiguities (the caller must not treat such a trace as evidence)."""
    trace, problems = [], []
    for gi, g in enumerate(session["groups"]):
        trace += [{"action": a, "state": {"rid": r, "tx": 0}} for a, r in g["pre"]]
        lines = []
        for rep in g["replies"]:
            lines += by_ray.get(rep["ray"], [])
        lines.sort(key=lambda x: (x[0], x[2], x[1]))
        for a, b in zip(lines, lines[1:]):
            if a[0] == b[0] and a[2] != b[2]:
                problems.append(("tie", gi, a[3][3:], b[3][3:]))
        trace += [json.loads(x[3][3:]) for x in lines]
        trace += [{"action": a, "state": {"rid": r, "tx": 0}} for a, r in g["post"]]
    return trace, problems


def conform(trace, path):
    path.write_text("".join(json.dumps(o, separators=(",", ":")) + "\n" for o in trace))
    rc = subprocess.run([EVERYSTATE, "conform", "-trace", str(path), "-config", "spec/Receipt.cfg",
                         "spec/Workbook.tla"], cwd=ROOT, capture_output=True, text=True)
    return rc.returncode, (rc.stdout + rc.stderr).strip().splitlines()[-2:]


def rows_check(session, dump):
    """Exactly-once rules from raw bytes and read-only rows. Returns a list of violations."""
    bad = []
    seqs = [j["seq"] for j in dump["journal"]]
    if seqs != list(range(1, len(seqs) + 1)):
        bad.append(f"journal seq not contiguous: {seqs}")
    for j in dump["journal"]:
        if json.loads(j["delta"])["tx_id"] != j["seq"]:
            bad.append(f"tx_id != seq at {j['seq']}")
    receipts = {r["request_id"]: r for r in dump["receipts"]}
    if len({r["tx"] for r in dump["receipts"]}) != len(receipts):
        bad.append("two receipts share a tx")
    results = defaultdict(set)
    successes = defaultdict(int)
    unkeyed = 0
    for g in session["groups"]:
        for rep in g["replies"]:
            c = rep["call"]
            if c[0] in ("init", "read") or rep["result"] is None:
                continue
            body = json.loads(rep["body"])
            if body.get("result", {}).get("isError"):
                continue
            if c[0] is None:
                unkeyed += 1
                continue
            results[c[0]].add(rep["result"])
            successes[c[0]] += 1
    for rid, rs in results.items():
        if len(rs) != 1:
            bad.append(f"key {rid}: {len(rs)} distinct result byte strings")
        if rid not in receipts:
            bad.append(f"key {rid}: acked but no receipt row")
        elif receipts[rid]["result"] not in rs:
            bad.append(f"key {rid}: receipt bytes differ from acked bytes")
    extra = set(receipts) - set(results)
    if extra:
        bad.append(f"receipts for unacked keys {sorted(extra)}")
    expected = 1 + len(results) + unkeyed
    if len(seqs) != expected:
        bad.append(f"journal has {len(seqs)} rows, expected 1 load + {len(results)} keyed + {unkeyed} unkeyed = {expected}")
    keyed_tx = {r["tx"] for r in dump["receipts"]}
    return bad, {"rows": len(seqs), "receipts": {k: v["tx"] for k, v in sorted(receipts.items())},
                 "keyed_successes": dict(successes), "unkeyed": unkeyed, "unkeyed_tx": sorted(set(seqs[1:]) - keyed_tx)}


def main():
    i = sys.argv.index("--")
    logs, books = sys.argv[1], sys.argv[i + 1:]
    by_ray = product_logs(logs)
    out = cf.WORK / "traces"
    out.mkdir(exist_ok=True)
    for book in books:
        session = json.loads((cf.WORK / "sessions" / f"{book}.json").read_text())
        dump = cf.inspect(book)
        (cf.WORK / "dumps").mkdir(exist_ok=True)
        (cf.WORK / "dumps" / f"{book}.json").write_text(json.dumps(dump))
        bad, info = rows_check(session, dump)
        trace, missing = assemble(session, by_ray)
        verdict = None
        if session.get("model", True):
            verdict = ("ambiguous", missing) if missing else conform(trace, out / f"{book}.jsonl")
        print(json.dumps({"book": book, "violations": bad, **info, "trace_len": len(trace),
                          "actions": " ".join(f"{o['action']}{o['state']['rid']}/{o['state']['tx']}" for o in trace),
                          "conform": verdict}))


if __name__ == "__main__":
    main()
