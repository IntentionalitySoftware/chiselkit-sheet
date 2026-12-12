"""Three transports for the identical trusted session protocol."""

import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from urllib.request import Request, urlopen

from reference import HERE, ROOT

NATIVE = ROOT / "target/release/m8-native"
M6 = ROOT / "tests/m6"
DEFAULTS = {"clock_ms": "1767225600000", "seed": "11"}


def workerd_tools():
    for path in (M6 / "config.capnp", M6 / "host.py", M6 / "exports.mjs"):
        if not path.is_file():
            raise SystemExit(f"M8 candidate requires M6 workerd tooling ({path.name}); sync M6 first")
    if not (shutil.which("workerd") or (ROOT / "target/m6-tools/node_modules/.bin/workerd").is_file()):
        raise SystemExit("M8 requires workerd@1.20261209.1; install the M5 tools and set PATH")


def read_records(db):
    (base, data), = db.execute("SELECT base, file FROM source")
    rows = db.execute("SELECT seq, delta FROM journal ORDER BY seq").fetchall()
    assert [i for i, _ in rows] == list(range(1, len(rows) + 1))
    return json.loads(base), data, [json.loads(raw) for _, raw in rows]


@contextmanager
def process(command, store, defaults):
    db = sqlite3.connect(store)
    db.execute("CREATE TABLE IF NOT EXISTS source(base TEXT, file BLOB)")
    db.execute("CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)")
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def send(packet):
        save = packet["save"]
        if save == "restore":
            base, data, deltas = read_records(db)
            packet = {"request": json.dumps({"op": "restore", "base": base, "deltas": deltas}),
                          "file": list(data)}
        if save == "defaults":
            packet["request"] = json.dumps({**json.loads(packet["request"]), **defaults})
        print(json.dumps(packet), file=proc.stdin, flush=True)
        line = proc.stdout.readline()
        assert line, f"{command[0]} closed unexpectedly"
        response = json.loads(line)
        ok = response.get("result", {}).get("ok")
        if save == "base" and ok:
            with db:
                db.execute("INSERT INTO source VALUES(?,?)", (json.dumps(ok["base"]), bytes(packet["file"])))
        if save in ("commit", "fail") and ok:
            db.execute("INSERT INTO journal(delta) VALUES(?)", (json.dumps(ok["delta"]),))
            if save == "fail":
                db.rollback()
                return {"aborted": True}
            db.commit()
        return response

    try:
        yield send
    finally:
        db.close()
        proc.stdin.close()
        proc.stdout.close()
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        assert code == 0, (command[0], code)


@contextmanager
def durable(directory, state, defaults):
    sys.path.insert(0, str(M6))
    from host import server

    with server(directory, state, defaults) as url:
        def send(packet):
            req = Request(url, data=json.dumps(packet).encode(), headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=120) as response:
                return json.load(response)
        yield send


class Peer(ExitStack):
    def __init__(self, kind, directory, module):
        super().__init__()
        self.kind = kind
        self.directory = directory
        directory.mkdir()
        self.state = directory / "storage"
        if kind == "workerd":
            workerd_tools()
            shutil.copyfile(module, directory / "facade.wasm")
            assert (directory / "facade.wasm").read_bytes() == module.read_bytes()
            (directory / "bundle.json").write_text("{}")
            (directory / "worker.mjs").write_text(
                (HERE / "abi.mjs").read_text() + "\n" + (HERE / "worker.mjs").read_text())
        else:
            self.command = [NATIVE] if kind == "native" else ["node", HERE / "node.mjs", module]
        self.start({"clock_ms": "0", "seed": "0"})

    def start(self, defaults):
        transport = (durable(self.directory, self.state, defaults) if self.kind == "workerd"
                     else process(self.command, self.state, defaults))
        self.send = self.enter_context(transport)

    def restart(self, records=None):
        self.close()
        if records:
            if self.kind == "workerd":
                path, = [p for p in (self.state / "m6-book").glob("*.sqlite")
                         if p.name != "metadata.sqlite"]
            else:
                path = self.state
            db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
            try:
                assert read_records(db) == records, "SQLite does not hold exactly the committed inputs"
            finally:
                db.close()
        self.start(DEFAULTS)

    def call(self, op, *, file=b"", error=None, save=None, **fields):
        packet = {"request": json.dumps(dict(op=op, **fields)), "file": list(file), "save": save}
        response = self.send(packet)
        if save == "fail":
            assert response == {"aborted": True}, response
            return
        if error:
            assert response == {"result": {"error": error}}, (op, error, str(response)[:320])
            return
        if op == "export":
            assert list(response) == ["file"], str(response)[:320]
            return bytes(response["file"])
        assert list(response) == ["result"] and list(response["result"]) == ["ok"], (
            op, str(response)[:320])
        return response["result"]["ok"]
