"""Driver for the staging caller. Results go to ~/.capy/work/results/*.jsonl."""
import base64, hashlib, json, os, time, urllib.request
from pathlib import Path

WORK = Path.home() / ".capy/work"
URL = os.environ.get("BENCH_URL", "https://chiselkit-staging-tier-caller.intentionalitysoft.workers.dev")
KEY = (WORK / "benchkey").read_text().strip()
BOOKS = WORK / "books"
BIND = {"t0": "T0", "t1": "T1", "t2": "T2", "t3full": "T3", "t3xlsx": "T4"}
RES = WORK / "results"; RES.mkdir(exist_ok=True)

def post(calls, parallel=False, keepDump=False, timeout=900):
    body = json.dumps({"calls": calls, "parallel": parallel, "keepDump": keepDump}).encode()
    req = urllib.request.Request(URL, data=body, method="POST",
                                 headers={"x-bench-key": KEY, "content-type": "application/json", "user-agent": "chiselkit-bench"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except Exception as e:
            err = e
            time.sleep(2 + attempt * 3)
    raise err

def wb(name):
    return "wb_" + hashlib.sha256(name.encode()).hexdigest()[:32]

def b64(path):
    return {"$bytes": base64.b64encode(Path(path).read_bytes()).decode()}

def log(name, rec):
    rec["at"] = time.time()
    with open(RES / name, "a") as f: f.write(json.dumps(rec) + "\n")

SMALL = json.loads((BOOKS / "small.json").read_text())
def edit_for(kind, i):
    if kind == "small": return [{"ref": f"B{2 + i % 9}", "input": str(1 + i % 40)}]
    if kind == "table": return [{"ref": f"F{2 + (i * 37) % 1000}", "input": str(1 + i % 300)}]
    if kind == "dcf": return [{"ref": f"B{4 + (i * 37) % 1000}", "input": str(500000 + i * 1000)}]
    if kind == "dcfx": return [{"ref": f"Projects!B{4 + (i * 37) % 1000}", "input": str(500000 + i * 1000)}]

def load_calls(tier, kind, w):
    T = BIND[tier]
    if kind == "small":
        return [{"tier": T, "method": "create", "workbook": w},
                {"tier": T, "method": "apply", "workbook": w, "input": {"requestId": 1, "edits": SMALL}}]
    if kind == "table":
        return [{"tier": T, "method": "open", "workbook": w, "input": {"format": "csv", "bytes": b64(BOOKS / "table10k.csv")}},
                {"tier": T, "method": "apply", "workbook": w, "input": {"requestId": 1, "edits": [
                    {"ref": f"{c}1003", "input": f"=SUM({c}2:{c}1001)"} for c in "FIJ"]}}]
    if kind == "dcf":
        return [{"tier": T, "method": "open", "workbook": w, "input": {"format": "csv", "bytes": b64(BOOKS / "dcf-flat.csv")}}]
    if kind == "dcfx":
        return [{"tier": T, "method": "open", "workbook": w, "input": {"format": "xlsx", "bytes": b64(BOOKS / "dcf.xlsx")}}]

def edits(tier, kind, w, start, n, rid0, chunk=50):
    out = []
    for s in range(start, start + n, chunk):
        calls = [{"tier": BIND[tier], "method": "apply", "workbook": w,
                  "input": {"requestId": rid0 + i, "edits": edit_for(kind, i)}} for i in range(s, min(start + n, s + chunk))]
        out += post(calls)["results"]
    return out

def read(tier, w):
    return {"tier": BIND[tier], "method": "read", "workbook": w, "input": {"ref": "A1", "limit": 1}}

def bench(tier, w, op, arg=None):
    c = {"tier": BIND[tier], "method": "bench", "workbook": w, "op": op}
    if arg is not None: c["arg"] = arg
    return c
