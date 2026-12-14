"""Redeploy-forced cold rounds. Each round redeploys every engine (new version: new isolates,
every Durable Object restarted), waits, then per tier reads each stored workbook once (cold open)
and creates one new workbook, each followed by a stats probe on the same object."""
import random, sys, time
from concurrent.futures import ThreadPoolExecutor
from drv import *
import cf

R0, R1, tag = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
KINDS = {t: ["probe", "new", "small", "table", "dcf"] + (["dcfx"] if t == "t3xlsx" else []) for t in BIND}
for r in range(R0, R1):
    with ThreadPoolExecutor(5) as ex:
        deps = list(ex.map(lambda k: cf.deploy_engine(k, r), BIND))
    for d in deps: log("deploys.jsonl", d)
    time.sleep(20)
    tiers = list(BIND); random.shuffle(tiers)
    for tier in tiers:
        kinds = KINDS[tier][:]; k0 = r % len(kinds); kinds = kinds[k0:] + kinds[:k0]
        calls = []
        for kind in kinds:
            w = wb(f"new:{tag}:{tier}:{r}") if kind == "new" else wb(f"{tag}:{tier}:{kind}")
            if kind == "probe":
                w = wb(f"probe:{tag}:{tier}")
                calls.append(bench(tier, w, "stats"))
            else:
                calls.append({"tier": BIND[tier], "method": "create", "workbook": w} if kind == "new" else read(tier, w))
            calls.append(bench(tier, w, "stats"))
        # warm repeats: the same reads again, now on open sessions
        for kind in kinds:
            if kind in ("new", "probe"): continue
            calls.append(read(tier, wb(f"{tag}:{tier}:{kind}")))
        res = post(calls)["results"]
        rec = {"round": r, "tier": tier, "order": kinds, "res": res}
        log("cold.jsonl", rec)
        cold = [(k, res[2*i]["ms"], res[2*i].get("ok"), (res[2*i+1].get("bench") or {}).get("round"),
                 ((res[2*i+1].get("bench") or {}).get("result") or {}).get("calls")) for i, k in enumerate(kinds)]
        print(r, tier, cold, "warm", [x["ms"] for x in res[2*len(kinds):]], flush=True)
