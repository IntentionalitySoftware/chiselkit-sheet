"""DO-cold samples without a redeploy. mode=abort: ctx.abort() then read. mode=idle: wait out eviction, then read."""
import sys, time
from drv import *
mode, reps, tag = sys.argv[1], int(sys.argv[2]), sys.argv[3]
KINDS = {t: ["small", "table", "dcf"] + (["dcfx"] if t == "t3xlsx" else []) for t in BIND}
for rep in range(reps):
    if mode == "idle": time.sleep(int(sys.argv[4]))
    for tier in BIND:
        for kind in KINDS[tier]:
            w = wb(f"{tag}:{tier}:{kind}")
            pre = [bench(tier, w, "stats")] + ([bench(tier, w, "abort")] if mode == "abort" else [])
            res = post(pre + [read(tier, w), bench(tier, w, "stats"), read(tier, w)])["results"] if mode == "abort" else post([read(tier, w), bench(tier, w, "stats"), read(tier, w)])["results"]
            log(f"evict_{mode}.jsonl", {"rep": rep, "tier": tier, "kind": kind, "res": res})
            m = res[-3]
            before = (res[0].get("bench") or {}).get("result") or {}
            after = (res[-2].get("bench") or {}).get("result") or {}
            print(rep, tier, kind, m.get("ms"), m.get("ok"), "warm", res[-1].get("ms"), "same_isolate", before.get("isolate") == after.get("isolate") if mode == "abort" else None, "engines", after.get("engines"), "objects", after.get("objects"), flush=True)
