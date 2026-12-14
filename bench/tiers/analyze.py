import json, statistics as st, collections, sys
from pathlib import Path
R = Path.home() / ".capy/work/results"
def q(xs, p):
    s = sorted(xs); return s[min(len(s) - 1, int(p * len(s)))] if s else None
def summ(xs):
    if not xs: return None
    return {"n": len(xs), "p50": q(xs, .5), "p95": q(xs, .95), "min": min(xs), "max": max(xs),
            "iqr": (q(xs, .25), q(xs, .75)), "sd": round(st.pstdev(xs), 1) if len(xs) > 1 else 0}
out = {}
# cold rounds: valid = served under the expected round and the isolate's first call
cold = collections.defaultdict(list); first_pos = collections.defaultdict(list); mem = collections.defaultdict(list); dropped = 0
warm_read = collections.defaultdict(list)
for l in open(R / "cold.jsonl"):
    d = json.loads(l)
    if d["round"] < 3: dropped += len(d["order"]); continue
    res = d["res"]; ks = d["order"]
    for i, k in enumerate(ks):
        m, s = res[2 * i], (res[2 * i + 1].get("bench") or {})
        r = s.get("result") or {}
        want_calls = 0 if k == "probe" else 1
        if s.get("round") != str(d["round"]) or r.get("calls") != want_calls or (k != "probe" and not m.get("ok")):
            dropped += 1; continue
        cold[(d["tier"], k)].append(m["ms"])
        if i == 0: first_pos[(d["tier"], k)].append(m["ms"])
        if r.get("wasmBytes"): mem[(d["tier"], k)].append(r["wasmBytes"])
    for j, k in enumerate([k for k in ks if k not in ("new", "probe")]):
        warm_read[(d["tier"], k)].append(res[2 * len(ks) + j]["ms"])
out["cold_dropped"] = dropped
out["cold"] = {f"{t}/{k}": summ(v) for (t, k), v in sorted(cold.items())}
out["cold_first_in_round"] = {f"{t}/{k}": summ(v) for (t, k), v in sorted(first_pos.items())}
out["wasm_after_cold_open_MB"] = {f"{t}/{k}": round(st.median(v) / 2**20, 2) for (t, k), v in sorted(mem.items())}
out["warm_read"] = {f"{t}/{k}": summ(v) for (t, k), v in sorted(warm_read.items())}
# abort: DO cold in a live isolate. engine_warm = the isolate's wasm instance already existed;
# engine_cold = the isolate was up (the pre-abort stats call started it) but this read instantiated the engine.
ab = collections.defaultdict(list); abad = 0
for l in open(R / "evict_abort.jsonl"):
    d = json.loads(l); r = d["res"]
    b = (r[0].get("bench") or {}).get("result") or {}; a = (r[3].get("bench") or {}).get("result") or {}
    if not r[2].get("ok") or b.get("isolate") != a.get("isolate"): abad += 1; continue
    cls = "engine_warm" if b.get("engines") == a.get("engines") else "engine_cold"
    ab[(d["tier"], d["kind"], cls)].append(r[2]["ms"])
out["abort_excluded"] = abad
out["abort_cold"] = {f"{t}/{k}/{c}": summ(v) for (t, k, c), v in sorted(ab.items())}
if (R / "evict_idle.jsonl").exists():
    idle = collections.defaultdict(list)
    for l in open(R / "evict_idle.jsonl"):
        d = json.loads(l); r = d["res"]; s = (r[1].get("bench") or {}).get("result") or {}
        idle[(d["tier"], d["kind"])].append((r[0]["ms"], s.get("calls"), s.get("objects"), s.get("engines")))
    out["idle"] = {f"{t}/{k}": v for (t, k), v in sorted(idle.items())}
# warm edits
import hashlib
WB_A = {"wb_" + hashlib.sha256(f"a:{t}:{k}".encode()).hexdigest()[:32] for t in ("t0","t1","t2","t3full","t3xlsx") for k in ("small","table","dcf","dcfx")}
we = {}
for l in open(R / "warm_edits.jsonl"):
    d = json.loads(l)
    if ":" in d["wb"] or d["wb"] not in WB_A: continue
    ms = [m for m in d["ms"][5:] if m is not None]
    we[f"{d['tier']}/{d['kind']}"] = summ(ms) | {"wasmMB": round(((d['stats'].get('bench') or {}).get('result') or {}).get('wasmBytes', 0) / 2**20, 2), "bad": len(d["bad"])}
out["warm_edit"] = we
deps = collections.defaultdict(list)
for l in open(R / "deploys.jsonl"):
    d = json.loads(l); deps[d["key"]].append(d)
out["deploys"] = {k: {"n": len(v), "upload_kib": v[-1]["upload_kib"], "gzip_kib": v[-1]["gzip_kib"],
                      "startup_ms": collections.Counter(x["startup_ms"] for x in v), "deploy_s": summ([x["deploy_s"] for x in v])} for k, v in deps.items()}
json.dump(out, open(R / "summary.json", "w"), indent=1, default=str)
for k, v in out.items():
    print("==", k)
    if isinstance(v, dict):
        for a, b in v.items(): print("  ", a, b)
    else: print("  ", v)
