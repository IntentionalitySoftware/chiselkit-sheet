import sys, json
from drv import *
tiers = sys.argv[1].split(",")
kinds = sys.argv[2].split(",")
tag = sys.argv[3]
for tier in tiers:
    for kind in kinds:
        if kind == "dcfx" and tier != "t3xlsx": continue
        w = wb(f"{tag}:{tier}:{kind}")
        r = post(load_calls(tier, kind, w))["results"]
        log("setup.jsonl", {"tier": tier, "kind": kind, "wb": w, "load": r})
        print(tier, kind, [(x.get("ms"), x.get("ok"), x.get("code") or x.get("rejected")) for x in r], flush=True)
        n = 300 if kind in ("dcf", "dcfx") else 200
        es = edits(tier, kind, w, 0, n, 2)
        bad = [e for e in es if not e.get("ok")]
        ms = sorted(e["ms"] for e in es if e.get("ok"))
        st = post([bench(tier, w, "stats")])["results"][0]
        log("warm_edits.jsonl", {"tier": tier, "kind": kind, "wb": w, "ms": [e.get("ms") for e in es], "bad": bad[:3], "stats": st})
        print("  edits", len(ms), "p50", ms[len(ms)//2] if ms else None, "p95", ms[int(len(ms)*.95)] if ms else None, "bad", len(bad), bad[:1], "stats", st.get("bench", {}).get("result"), flush=True)
