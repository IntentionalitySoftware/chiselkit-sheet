"""Staging deploys for the tier study (account from CLOUDFLARE_ACCOUNT_ID; token never printed).
Every name starts with chiselkit-staging-tier-; engines have no URL, the caller has a key-gated workers.dev URL."""
import json, os, re, subprocess, sys, time
from pathlib import Path

WORK = Path.home() / ".capy/work"
CF = WORK / "cf"
TIERS = {"t0": "tier0_calc", "t1": "tier1_table", "t2": "tier2_finance", "t3full": "tier3_full", "t3xlsx": "tier3_xlsx"}
BIND = {"T0": "t0", "T1": "t1", "T2": "t2", "T3": "t3full", "T4": "t3xlsx"}
PREFIX = "chiselkit-staging-tier-"

def wrangler(*args, stdin=None, check=True):
    p = subprocess.run(["npx", "wrangler", *args], cwd=CF, input=stdin, text=True, capture_output=True,
                       env={**os.environ, "WRANGLER_SEND_METRICS": "false", "CI": "1"})
    out = p.stdout + p.stderr
    if check and p.returncode: raise RuntimeError(f"wrangler {args[:2]} failed:\n{out[-3000:]}")
    return out

def stage_engine(key, round_=0):
    d = WORK / "stage" / key; d.mkdir(parents=True, exist_ok=True)
    src = WORK / "dist" / TIERS[key]
    for f in ("sheets.mjs", "engine.wasm"): (d / f).write_bytes((src / f).read_bytes())
    cfg = json.loads((src / "wrangler.json").read_text())
    assert cfg["workers_dev"] is False and cfg["preview_urls"] is False and "routes" not in cfg
    cfg["name"] = PREFIX + key
    cfg["vars"] = {"BENCH_ROUND": str(round_)}
    (d / "wrangler.json").write_text(json.dumps(cfg, indent=2))
    return d

def deploy_engine(key, round_):
    d = stage_engine(key, round_)
    t = time.time()
    out = wrangler("deploy", "--config", str(d / "wrangler.json"), "--var", f"BENCH_ROUND:{round_}")
    took = time.time() - t
    up = re.search(r"Total Upload:\s*([\d.]+)\s*KiB\s*/\s*gzip:\s*([\d.]+)\s*KiB", out)
    st = re.search(r"Worker Startup Time:\s*(\d+)\s*ms", out)
    ver = re.search(r"Current Version ID:\s*([0-9a-f-]+)", out)
    return {"key": key, "round": round_, "deploy_s": round(took, 1), "upload_kib": up and float(up[1]),
            "gzip_kib": up and float(up[2]), "startup_ms": st and int(st[1]), "version": ver and ver[1]}

def deploy_caller():
    d = WORK / "stage" / "caller"; d.mkdir(parents=True, exist_ok=True)
    (d / "caller.mjs").write_text((Path(__file__).parent / "caller.mjs").read_text())
    cfg = {"name": PREFIX + "caller", "main": "caller.mjs", "compatibility_date": "2026-11-01",
           "workers_dev": True, "preview_urls": False,
           "services": [{"binding": b, "service": PREFIX + k, "entrypoint": "Sheets"} for b, k in BIND.items()]}
    (d / "wrangler.json").write_text(json.dumps(cfg, indent=2))
    out = wrangler("deploy", "--config", str(d / "wrangler.json"))
    keyfile = WORK / "benchkey"
    if not keyfile.exists(): keyfile.write_text(os.urandom(24).hex())
    wrangler("secret", "put", "BENCH_KEY", "--config", str(d / "wrangler.json"), stdin=keyfile.read_text())
    url = re.search(r"https://\S+workers\.dev", out)
    return url and url[0]

if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "engine": print(json.dumps(deploy_engine(sys.argv[2], int(sys.argv[3]))))
    elif cmd == "caller": print(deploy_caller())
