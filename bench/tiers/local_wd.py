"""Local workerd cross-check: one workerd process per tier (engine + caller), restarted to force cold isolates.
Measures cold reads (first call after restart), warm reads, warm edits, and process RSS/HWM after opens."""
import json, os, select, subprocess, sys, time
from pathlib import Path
WORK = Path.home() / ".capy/work"
WD = WORK / "tools/bin/workerd"
TIERS = {"t0": "tier0_calc", "t1": "tier1_table", "t2": "tier2_finance", "t3full": "tier3_full", "t3xlsx": "tier3_xlsx"}
BINDS = {"t0": "T0", "t1": "T1", "t2": "T2", "t3full": "T3", "t3xlsx": "T4"}
KEY = (WORK / "benchkey").read_text().strip()

def stage(tier):
    d = WORK / "wd" / tier; d.mkdir(parents=True, exist_ok=True)
    src = WORK / "dist" / TIERS[tier]
    for f in ("sheets.mjs", "engine.wasm"): (d / f).write_bytes((src / f).read_bytes())
    (d / "caller.mjs").write_text((Path(__file__).parent / "caller.mjs").read_text())
    (d / "key.txt").write_text(KEY)
    (d / "config.capnp").write_text(f'''using W = import "/workerd/workerd.capnp";
const config :W.Config = (
  sockets = [(name = "http", address = "127.0.0.1:0", http = (), service = "caller")],
  services = [
    (name = "state", disk = (writable = true)),
    (name = "sheets", worker = (
      compatibilityDate = "2026-11-01",
      modules = [(name = "sheets.mjs", esModule = embed "sheets.mjs"), (name = "engine.wasm", wasm = embed "engine.wasm")],
      bindings = [(name = "WORKBOOKS", durableObjectNamespace = "WorkbookObject"), (name = "BENCH_ROUND", text = "local")],
      durableObjectNamespaces = [(className = "WorkbookObject", uniqueKey = "bench-{tier}", enableSql = true)],
      durableObjectStorage = (localDisk = "state"))),
    (name = "caller", worker = (
      compatibilityDate = "2026-11-01",
      modules = [(name = "caller.mjs", esModule = embed "caller.mjs")],
      bindings = [(name = "{BINDS[tier]}", service = (name = "sheets", entrypoint = "Sheets")), (name = "BENCH_KEY", text = embed "key.txt")]))
  ]
);
''')
    (d / "state").mkdir(exist_ok=True)
    return d

def start(d):
    r, w = os.pipe()
    log = open(d / "workerd.log", "ab")
    p = subprocess.Popen([str(WD), "serve", "config.capnp", "-d", f"state={d/'state'}", "--control-fd", str(w)],
                         pass_fds=(w,), cwd=d, stdout=log, stderr=log)
    os.close(w)
    t = time.time()
    with os.fdopen(r, "rb") as c:
        assert select.select([c], [], [], 60)[0], "workerd did not bind"
        port = json.loads(c.readline())["port"]
    return p, f"http://127.0.0.1:{port}/", time.time() - t

def mem(p):
    s = Path(f"/proc/{p.pid}/status").read_text()
    return {k: int(l.split()[1]) * 1024 for l in s.splitlines() for k in ("VmRSS", "VmHWM") if l.startswith(k + ":")}

if __name__ == "__main__":
    tiers = sys.argv[1].split(","); rounds = int(sys.argv[2])
    out = open(WORK / "results/local_wd.jsonl", "a")
    for tier in tiers:
        d = stage(tier)
        p, url, boot = start(d)
        os.environ["BENCH_URL"] = url
        import importlib, drv; importlib.reload(drv)
        kinds = ["small", "table", "dcf"] + (["dcfx"] if tier == "t3xlsx" else [])
        m0 = mem(p)
        for kind in kinds:
            w = drv.wb(f"local:{tier}:{kind}")
            res = drv.post(drv.load_calls(tier, kind, w))["results"]
            n = 300 if kind in ("dcf", "dcfx") else 200
            es = drv.edits(tier, kind, w, 0, n, 2)
            out.write(json.dumps({"phase": "setup", "tier": tier, "kind": kind, "load": [r.get("ms") for r in res], "edit_ms": [e.get("ms") for e in es], "bad": sum(1 for e in es if not e.get("ok")), "mem": mem(p)}) + "\n"); out.flush()
            print(tier, kind, "load", [r.get("ms") for r in res], "edits ok", sum(1 for e in es if e.get("ok")), flush=True)
        p.terminate(); p.wait()
        for r in range(rounds):
            p, url, boot = start(d); os.environ["BENCH_URL"] = url; importlib.reload(drv)
            m_start = mem(p)
            order = ["probe", "new"] + kinds; k0 = r % len(order); order = order[k0:] + order[:k0]
            calls = []
            for kind in order:
                w = drv.wb(f"probe:local:{tier}") if kind == "probe" else drv.wb(f"newlocal:{tier}:{r}") if kind == "new" else drv.wb(f"local:{tier}:{kind}")
                calls.append(drv.bench(tier, w, "stats") if kind == "probe" else {"tier": BINDS[tier], "method": "create", "workbook": w} if kind == "new" else drv.read(tier, w))
                calls.append(drv.bench(tier, w, "stats"))
            for kind in kinds: calls.append(drv.read(tier, drv.wb(f"local:{tier}:{kind}")))
            t = time.time(); res = drv.post(calls)["results"]; wall = time.time() - t
            rec = {"phase": "cold", "tier": tier, "round": r, "boot_s": boot, "order": order, "res": res, "mem_start": m_start, "mem_end": mem(p)}
            out.write(json.dumps(rec) + "\n"); out.flush()
            print(tier, r, [(k, res[2*i]["ms"]) for i, k in enumerate(order)], "warm", [x["ms"] for x in res[2*len(order):]], rec["mem_end"], flush=True)
            p.terminate(); p.wait()
