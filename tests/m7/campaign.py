"""Randomized SIGKILL conformance campaign on the real hosts.

Each round is one model-sized session (keys 1, 3, 2, 4; one timeout/retry) with a
SIGKILL at a random instant during one keyed request, plus random idle crashes.
The driver logs only Send/Timeout and a Crash after the process is reaped. Each
round must conform, end with rows 1..5 and one receipt per key, and return every
acknowledged result byte for byte after another restart.

usage: python3 tests/m7/campaign.py {do|cli} ROUNDS [FIRST_SEED]
"""
import json, os, random, select, shutil, signal, subprocess, sys, tempfile, time, threading
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import adversarial as A
from session import extract, event, rows as cli_rows
from host import HERE as M6HERE, ROOT, dump, journals
import volatile

E = str(ROOT / "target/m7-tools/node_modules/.bin/everystate")
HOSTS = [volatile.HOST, volatile.RESTART]


class Host:
    def __init__(self, kind, d, host, log):
        self.kind, self.d = kind, d
        dump(d / "host.json", {**host, "m7_trace": True} if kind == "do" else host)
        if kind == "cli":
            self.p = subprocess.Popen([A.CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                                       "--journal", "journal.jsonl"], cwd=d, stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=log, env={**os.environ, "M7_TRACE": "1"})
            self.c = A.StdioRaw(self.p)
        else:
            binary = shutil.which("workerd") or ROOT / "target/m6-tools/node_modules/.bin/workerd"
            (d / "state").mkdir(exist_ok=True)
            shutil.copy(M6HERE / "config.capnp", d)
            r, w = os.pipe()
            self.p = subprocess.Popen([binary, "serve", "config.capnp", "-d", f"state={d / 'state'}",
                                       "--control-fd", str(w)], pass_fds=(w,), cwd=d, stdout=log, stderr=log)
            os.close(w)
            with os.fdopen(r, "rb") as control:
                assert select.select([control], [], [], 30)[0]
                port = json.loads(control.readline())["port"]
            self.c = A.HttpRaw(f"http://127.0.0.1:{port}", "camp")

    def kill(self):
        self.p.send_signal(signal.SIGKILL)
        self.p.wait()


def state(d, kind):
    if kind == "cli":
        if not (d / "journal.jsonl").exists():
            return [], {}
        rows = cli_rows(d, kind)
        return [r["tx_id"] for r in rows], {r["receipt"]["request_id"]: r["tx_id"] for r in rows if r.get("receipt")}
    js = journals(d / "state") if (d / "state").exists() else []
    if not js:
        return [], {}
    (f, deltas), = js
    import sqlite3
    with sqlite3.connect(f"{f.as_uri()}?mode=ro", uri=True) as db:
        rec = dict(db.execute("SELECT request_id, tx FROM receipts"))
    return [x["tx_id"] for x in deltas], rec


def round_(kind, seed, d):
    rng = random.Random(seed)
    A.fixture(d, kind)
    path = d / "product.log"
    marks = []
    acked = {}
    hi = [0]
    log = path.open("xb", buffering=0)

    def mark(a, r=0):
        marks.append((os.fstat(log.fileno()).st_size, event(a, r)))

    def boot():
        h = Host(kind, d, HOSTS[hi[0] % 2], log); hi[0] += 1
        return h

    def crash(h):
        h.kill(); mark("Crash")

    h = boot()
    h.c.send(A.INIT)
    order = [1, 3, 2, 4]
    kill_at = rng.randrange(4)
    delay = rng.random() * (0.004 if kind == "cli" else 0.03)
    idle_crashes = {i for i in range(4) if rng.random() < 0.3}
    timed_out = False
    for i, rid in enumerate(order):
        units = rng.randint(1, 9)
        if i == kill_at:
            mark("Send", rid)
            out = {}
            t = threading.Thread(target=lambda: out.setdefault("r", _safe(h.c, A.keyed(rid, rid, units))))
            t.start(); time.sleep(delay)
            crash(h); t.join(10)
            reply = out.get("r")
            if reply and b'"result"' in reply:
                acked[rid] = A.raw_result(reply)[0]
            else:
                mark("Timeout", rid); timed_out = True
                h = boot(); h.c.send(A.INIT)
                mark("Send", rid)
                acked[rid] = A.result_of(h.c.send(A.keyed(100 + rid, rid, rng.randint(1, 9))))[0]
            if h.p.poll() is not None:
                h = boot(); h.c.send(A.INIT)
        else:
            mark("Send", rid)
            acked[rid] = A.result_of(h.c.send(A.keyed(rid, rid, units)))[0]
        if i in idle_crashes:
            crash(h); h = boot(); h.c.send(A.INIT)
    h.kill(); mark("Crash")
    events = extract(path, marks)
    trace = d / "trace.jsonl"
    trace.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events))
    rc = subprocess.run([E, "conform", "-trace", trace, "-config", "spec/Receipt.cfg", "spec/Workbook.tla"],
                        cwd=ROOT, capture_output=True, text=True)
    rows, rec = state(d, kind)
    problems = []
    if rc.returncode:
        problems.append("conform %d: %s" % (rc.returncode, (rc.stdout + rc.stderr)[:600]))
    if rows != list(range(1, len(rows) + 1)) or len(rows) != 5 or sorted(rec) != [1, 2, 3, 4] \
            or sorted(rec.values()) != [2, 3, 4, 5]:
        problems.append(f"durable rows {rows} receipts {rec}")
    # every acked reply byte-identical after one more restart
    h = boot(); h.c.send(A.INIT)
    for rid, raw in acked.items():
        got = A.raw_result(h.c.send(A.keyed(500 + rid, rid, 1)))[0]
        if got != raw:
            problems.append(f"key {rid}: acked bytes changed")
    h.kill()
    log.close()
    if state(d, kind)[0] != rows:
        problems.append("post-campaign retries appended")
    acts = [(e["action"], e["state"]["rid"], e["state"]["tx"]) for e in events]
    return problems, acts, timed_out


def _safe(c, m):
    try:
        return c.send(m)
    except Exception:
        return None


if __name__ == "__main__":
    kind, n, start = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 0
    fails = timeouts = 0
    shapes = set()
    for s in range(start, start + n):
        with tempfile.TemporaryDirectory() as name:
            try:
                problems, acts, to = round_(kind, s, Path(name))
            except Exception as exc:
                problems, acts, to = [f"harness {type(exc).__name__}: {exc}"], [], False
        timeouts += to
        shapes.add(tuple(a for a in acts if a[0] in ("Apply", "JournalAppend", "Crash", "Timeout", "Restart", "Reuse"))[:12])
        if problems:
            fails += 1
            print(f"FAIL {kind} seed {s}: {problems}\n  trace {acts}", flush=True)
            if fails >= 3:
                break
    print(f"{kind}: {n} rounds from seed {start}, {fails} failing, {timeouts} killed mid-request, {len(shapes)} distinct shapes", flush=True)
