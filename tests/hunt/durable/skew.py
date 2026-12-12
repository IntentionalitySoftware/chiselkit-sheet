"""Hunt 2 regression: a journal written by an older build must not replay silently to other values.

A DO journal row holds only the inputs of a transaction (tx, clock, seed, ops). Facade::restore
checks that the replay reproduces those inputs, never the values, and FacadeObject.open rewrites
state_commitment on every cold open without comparing it. So a redeploy that changes any formula
result reopens an existing workbook with different committed values and a new commitment.

Oracle (hunt brief): every acknowledged write stays readable; a version change either reproduces the
committed values (the stored commitment survives the cold open and the read equals the last
acknowledged result) or fails with a typed refusal. Silent drift fails this test.

  python3 -Bu tests/hunt/durable/skew.py           # m7-written journal, HEAD worker: FAILS at a87ef43
  python3 -Bu tests/hunt/durable/skew.py --twin    # HEAD-written journal, HEAD worker: passes
  python3 -Bu tests/hunt/durable/skew.py --capture <old dist dir> <out.json>  # re-record from another build

Needs target/release/engine-facade-cli and facade/worker/dist (npm run build) and workerd
(scripts/verify-m6.sh installs it under target/m6-tools).
"""
import hashlib, json, shutil, sqlite3, sys, tempfile, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tests/m6"))
import host as m6host  # noqa: E402
import subprocess  # noqa: E402

CLI = ROOT / "target/release/engine-facade-cli"
DIST = ROOT / "facade/worker/dist"
HOST = {"load": {"clock_ms": 1704067200000, "seed": 73}, "edit": {"clock_ms": 1740787200000, "seed": 227}, "audit": True}


def bundle(directory):
    for name in ("book.json", "app.facade.json"):
        shutil.copy(HERE / "skew" / name, directory / name)
    subprocess.run([CLI, "generate", "--book", directory / "book.json", "--facade", directory / "app.facade.json",
                    "--out", directory / "bundle.json", "--budget", "1000000"], check=True, capture_output=True)
    return hashlib.sha256((directory / "bundle.json").read_bytes()).hexdigest()


def post(url, name, args, rid=None):
    params = {"name": name, "arguments": args}
    if rid is not None:
        params["_meta"] = {"chiselkit.dev/requestId": rid}
    request = urllib.request.Request(url + "/mcp/book", method="POST", data=json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}).encode(),
        headers={"accept": "application/json, text/event-stream", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def database(state):
    files = [p for p in (state / "m6-book").glob("*.sqlite") if p.name != "metadata.sqlite"]
    assert len(files) == 1, files
    return files[0]


def stage(dist, directory):
    for name in ("worker.mjs", "facade.wasm"):
        shutil.copy(Path(dist) / name, directory / name)


def record(dist, directory):
    """Run one keyed write on `dist`; return the durable rows and the acknowledged result."""
    stage(dist, directory)
    state = directory / "state"
    with m6host.server(directory, state, HOST) as url:
        status, body = post(url, "set_units", {"units": 9}, rid=1)
        assert status == 200, body
    with sqlite3.connect(database(state)) as db:
        journal = [row[0] for row in db.execute("SELECT delta FROM journal ORDER BY seq")]
        commitment, = db.execute("SELECT digest FROM state_commitment").fetchone()
    return {"journal": journal, "commitment": commitment, "acknowledged": json.loads(body)["result"]}


def main():
    args = sys.argv[1:]
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        digest = bundle(directory)
        fixture = json.loads((HERE / "skew" / "m7-written.json").read_text())
        assert digest == fixture["bundle_sha256"], "bundle bytes changed; this is a bundle change, not a build change"
        if args[:1] == ["--capture"]:
            recorded = record(args[1], directory)
            Path(args[2]).write_text(json.dumps({"bundle_sha256": digest, "written_by": args[1], **recorded}, indent=1) + "\n")
            return
        if args[:1] == ["--twin"]:
            recorded = record(DIST, directory)
            shutil.rmtree(directory / "state")
        else:
            recorded = fixture
        # A fresh object whose SQLite holds exactly the durable rows the writer left behind.
        stage(DIST, directory)
        state = directory / "state"
        with m6host.server(directory, state, HOST) as url:
            post(url, "read_probes", {})
        with sqlite3.connect(database(state)) as db:
            db.execute("DELETE FROM receipts")
            db.execute("DELETE FROM journal")
            db.executemany("INSERT INTO journal(seq, delta) VALUES (?, ?)", enumerate(recorded["journal"], 1))
            db.execute("DELETE FROM state_commitment")
            db.execute("INSERT INTO state_commitment(digest) VALUES (?)", (recorded["commitment"],))
        with m6host.server(directory, state, HOST) as url:
            status, body = post(url, "read_probes", {})
        with sqlite3.connect(database(state)) as db:
            commitment, = db.execute("SELECT digest FROM state_commitment").fetchone()
        if status != 200:
            code = json.loads(body).get("code")
            assert code, f"cold open failed without a typed refusal: {status} {body[:300]}"
            print(f"PASS: typed refusal {code} on a journal this build cannot reproduce")
            return
        values = json.loads(body)["result"]["structuredContent"]
        drift = {k: (v, values.get(k)) for k, v in recorded["acknowledged"]["structuredContent"].items() if values.get(k) != v}
        assert commitment == recorded["commitment"] and not drift, (
            "silent replay drift: cold open accepted the journal, rewrote state_commitment "
            f"{recorded['commitment'][:12]} -> {commitment[:12]} and changed acknowledged values "
            + json.dumps(drift))
        print("PASS: cold open reproduced the committed state", commitment[:12])


if __name__ == "__main__":
    main()
