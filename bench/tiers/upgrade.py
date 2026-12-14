"""Move a stored workbook up a tier: dump its SQLite tables from the smaller build's object,
load them into a fresh object on the bigger build, then the first read there replays it."""
import sys
from drv import *
src_tier, kind, dst_tier, n = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
src = wb(f"a:{src_tier}:{kind}")
dst = wb(f"up:{n}:{src_tier}:{dst_tier}:{kind}")
calls = [bench(src_tier, src, "dump"),
         bench(dst_tier, dst, "load", {"$prev": "dump"}),
         read(dst_tier, dst), bench(dst_tier, dst, "stats"), read(dst_tier, dst),
         {"tier": BIND[dst_tier], "method": "apply", "workbook": dst, "input": {"requestId": 900001, "edits": edit_for(kind, 7)}},
         read(src_tier, src)]
res = post(calls)["results"]
log("upgrade.jsonl", {"src": src_tier, "dst": dst_tier, "kind": kind, "n": n, "res": res})
print(src_tier, "->", dst_tier, kind, [(r.get("ms"), r.get("ok"), r.get("code"), r.get("first"), (r.get("bench") or {}).get("result", {}).get("wasmBytes") if isinstance((r.get("bench") or {}).get("result"), dict) else None, r.get("rejected")) for r in res])
