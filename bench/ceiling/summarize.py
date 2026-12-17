"""Summarise ceiling measurement JSONL files (CHIS-176) into per-size tables (median, min-max, n)."""
import json, sys, statistics
from collections import defaultdict

def load(paths):
    for p in paths:
        for line in open(p):
            yield json.loads(line)

def fmt(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs: return "-"
    m = statistics.median(xs)
    s = "%.2f" % (m / 1000)
    if len(xs) > 1: s += " (%.2f-%.2f, n=%d)" % (xs[0] / 1000, xs[-1] / 1000, len(xs))
    return s

rows = defaultdict(lambda: defaultdict(list))
meta = {}
for d in load(sys.argv[1:]):
    if "shape" not in d or "size" not in d or d.get("step") in (None,) or d["step"].startswith(("percall", "read-n", "apply", "changes")): continue
    key = (d["target"], d["shape"], d["size"])
    meta.setdefault(key, {"cells": d.get("cells"), "formulas": d.get("formulas")})
    st = d["step"]
    if "ok" in d and not d["ok"]:
        rows[key]["fail"].append("%s: %s %s" % (st, d.get("code"), (d.get("message") or "")[:90]))
        continue
    if st == "open": rows[key]["open"].append(d["ms"]); rows[key]["wasmOpen"].append(d.get("wasmMiB")); rows[key]["csv"].append(d.get("csvBytes"))
    elif st == "edit-leaf": rows[key]["leaf"].append(d["ms"])
    elif st == "edit-global": rows[key]["global"].append(d["ms"])
    elif st == "mem-after-edits": rows[key]["wasmEdit"].append(d.get("wasmMiB")); rows[key]["rss"].append(d.get("rssMiB"))
    elif st == "cold-session": rows[key]["coldS"].append(d["ms"])
    elif st == "cold-isolate":
        fresh = d.get("isolateBefore") is None or d.get("isolate") != d.get("isolateBefore")
        if d["target"] == "local" or (d.get("isolateBefore") is not None and fresh): rows[key]["coldI"].append(d["ms"])
        else: rows[key]["coldIstale"].append(d["ms"])
    elif st == "edit-after-cold": rows[key]["after"].append(d["ms"])

print("| target | shape | size | cells | formulas | CSV MB | open s | leaf edit s | global edit s | cold (session) s | cold (fresh isolate) s | WASM MiB open/after edits | failures |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for key in sorted(rows, key=lambda k: (k[0], k[1], k[2])):
    r = rows[key]; m = meta[key]
    csv = r["csv"][0] / 1e6 if r["csv"] and r["csv"][0] else None
    wo = r["wasmOpen"][0] if r["wasmOpen"] else None
    we = r["wasmEdit"][0] if r["wasmEdit"] else None
    print("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s / %s | %s |" % (key[0], key[1], key[2], m["cells"], m["formulas"],
        "%.1f" % csv if csv else "-", fmt(r["open"]), fmt(r["leaf"]), fmt(r["global"]), fmt(r["coldS"]), fmt(r["coldI"]), wo, we,
        "; ".join(r["fail"])[:200] or ""))
