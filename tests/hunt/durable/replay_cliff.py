"""Hunt 2 regression: a long journal makes every request to a DCF workbook replay it in full.

FacadeObject.open replays the whole journal (full recalculation per row, no snapshot) inside
blockConcurrencyWhile. DCF costs ~40 ms a row on workerd. Once a cold open takes longer than
workerd's ~10 s in-process idle eviction, the object is evicted right after it answers, so the
next request replays again: every request then costs the full replay and each write makes it
longer. Writes stay durable; the workbook becomes unusable, then passes Cloudflare's 30 s
blockConcurrencyWhile and default 30 s CPU limits (developers.cloudflare.com/durable-objects/api/state/,
/durable-objects/platform/limits/).

Oracle (hunt brief, capacity): a cold open finishes within 15 s and later requests are warm (one
M7 Restart line for three reads).

  python3 -Bu tests/hunt/durable/replay_cliff.py          # 300 DCF edits: FAILS at a87ef43
  python3 -Bu tests/hunt/durable/replay_cliff.py --twin   # 100 DCF edits: passes

Needs target/release/engine-facade-cli, facade/worker/dist and workerd (scripts/verify-m6.sh).
"""
import json, re, shutil, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests/m6"), str(ROOT / "tests/m3")]
import host as m6host  # noqa: E402
from m6.run import generate  # noqa: E402
from m6.scenario import author  # noqa: E402

HOST = {"load": {"clock_ms": 1704067200000, "seed": 73}, "edit": {"clock_ms": 1740787200000, "seed": 227},
        "audit": True, "m7_trace": True}
RATES = (0.109375, 0.1171875, 0.125, 0.1328125, 0.140625)


def post(url, name, args):
    request = urllib.request.Request(url + "/mcp/book", method="POST", data=json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).encode(),
        headers={"accept": "application/json, text/event-stream", "content-type": "application/json"})
    start = time.perf_counter()
    with urllib.request.urlopen(request, timeout=600) as response:
        assert response.status == 200
        json.loads(response.read())["result"]["structuredContent"]
    return time.perf_counter() - start


def main():
    edits = 100 if sys.argv[1:] == ["--twin"] else 300
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        case, _ = author("dcf", 6001, False)
        generate(directory, case["book"], case["spec"])
        for name in ("worker.mjs", "facade.wasm"):
            (directory / name).write_bytes((ROOT / "facade/worker/dist" / name).read_bytes())
        state = directory / "state"
        with m6host.server(directory, state, HOST) as url:
            for i in range(edits):
                post(url, "set_hurdle_rate", {"discount_rate": RATES[i % len(RATES)]})
        # Restart in a fresh process whose console (the M7 trace lines) goes to a file.
        log = directory / "workerd.log"
        binary = shutil.which("workerd") or ROOT / "target/m6-tools/node_modules/.bin/workerd"
        with open(log, "wb") as sink:
            proc = subprocess.Popen([binary, "serve", "config.capnp", "-d", f"state={state}", "-s", "http=127.0.0.1:18787"],
                                    cwd=directory, stdout=sink, stderr=sink)
            try:
                for _ in range(100):
                    try:
                        urllib.request.urlopen("http://127.0.0.1:18787/", timeout=1)
                    except urllib.error.HTTPError:
                        break
                    except OSError:
                        time.sleep(0.1)
                times = [post("http://127.0.0.1:18787", "read_valuation", {}) for _ in range(3)]
            finally:
                proc.terminate()
                proc.wait(10)
        restarts = len(re.findall(r'"action":"Restart"', log.read_text()))
    print(f"{edits + 1} journal rows: reads took {', '.join(f'{t:.1f} s' for t in times)}; {restarts} Restart line(s)")
    assert times[0] <= 15 and restarts == 1, (
        f"cold open {times[0]:.1f} s (warning line 15 s) and {restarts} full replays for 3 reads: "
        "the object is evicted after each long replay, so every request replays the whole journal")
    print("PASS")


if __name__ == "__main__":
    main()
