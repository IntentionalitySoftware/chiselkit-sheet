"""Shared harness for the M10 gate (docs/contracts/m10.md).

The engine Worker runs in local workerd as the service "sheets" with no
socket. The gate's caller Worker (caller.mjs) is the only service with a
socket; it reaches the engine's Sheets entrypoint over a Service Binding, the
way CanvasView's gateway will. Only copies of sheets/worker/dist are run."""

import base64
import json
import os
import secrets
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE)]
import schema  # noqa: E402

WORKER = ROOT / "sheets/worker"
DIST = WORKER / "dist"
UNIQUE = "m10-sheets"
METHODS = ["create", "open", "inspect", "resolve", "read", "apply", "export", "lastEdited", "destroy"]
WRITES = {"create", "open", "apply", "destroy"}
LIMITS = {"maxRequestBytes": 1048576, "maxEdits": 500, "maxReadCells": 10000, "maxCellText": 32767,
          "maxDeltaBytes": 4194304, "maxResultBytes": 10485760, "maxFormulaNesting": 64,
          "contextMaxAgeMs": 30000, "contextMaxFutureMs": 5000, "maxRequestId": 9007199254740991,
          "maxStoredValueBytes": 8000000, "snapshotEvery": 64}
SIZE_CODES = {"RequestTooLarge": "maxRequestBytes", "BatchLimitExceeded": "maxEdits",
              "ReadLimitExceeded": "maxReadCells", "CellTooLong": "maxCellText", "DeltaTooLarge": "maxDeltaBytes",
              "ResultTooLarge": "maxResultBytes", "FormulaNestingExceeded": "maxFormulaNesting"}
RETRYABLE = {"EngineUnavailable", "EngineMismatch", "MigrationFailed"}
# Later milestones may add methods, limits and apply value keys, but only those listed in
# tests/m11/additions.json and tests/m12/additions.json (docs/contracts/m11.md §1, m12.md §1); the
# M10 parts stay exact here. M12 adds no apply value key without its new diffLimit input.
def _later():
    merged = {"methods": [], "writes": [], "limits": {}, "applyValueKeys": [], "errors": []}
    for milestone in ("m11", "m12"):
        part = json.loads((Path(__file__).resolve().parents[1] / milestone / "additions.json").read_text())
        for key in ("methods", "writes", "applyValueKeys", "errors"):
            merged[key] += part[key]
        merged["limits"].update(part["limits"])
    return merged


LATER = _later()
REQUIRED_CODES = {
    "InvalidContext": set(METHODS), "TenantMismatch": set(METHODS), "RoleForbidden": WRITES,
    "WorkbookNotFound": set(METHODS) - {"create", "open", "destroy"}, "WorkbookExists": {"create", "open"},
    "Deleted": set(METHODS) - {"destroy"},
    "InvalidRequest": set(METHODS), "RequestTooLarge": set(METHODS) - {"open"}, "RequestMismatch": {"apply"},
    "InvalidXlsx": {"open"}, "InvalidCsv": {"open"}, "ExportFailed": {"export"},
    "MissingSheet": {"resolve", "read", "apply", "lastEdited"},
    "InvalidReference": {"resolve", "read", "apply", "lastEdited"},
    "MissingName": {"resolve", "read", "apply", "lastEdited"},
    "AmbiguousName": {"resolve", "read", "apply", "lastEdited"},
    "NonRangeName": {"resolve", "read", "apply", "lastEdited"},
    "NotSingleCell": {"apply"}, "InvalidEdit": {"apply"}, "BatchLimitExceeded": {"apply"},
    "ReadLimitExceeded": {"read", "lastEdited"}, "CellTooLong": {"open", "apply"}, "DeltaTooLarge": {"apply"},
    "FormulaNestingExceeded": {"open", "apply"}, "ResultTooLarge": {"apply", "read", "lastEdited", "export"},
    "EngineMismatch": set(METHODS) - {"destroy"}, "MigrationFailed": set(METHODS) - {"destroy"},
    "EngineUnavailable": set(METHODS),
}
HOST = {"load": {"clock_ms": "1704067200000", "seed": "73"},
        "edit": {"clock_ms": "1740787200000", "seed": "227"}}
WORKERD_DATE = "2026-11-01"


def workerd_binary():
    found = shutil.which("workerd")
    if found:
        return found
    local = ROOT / "target/m6-tools/node_modules/.bin/workerd"
    if not local.exists():
        subprocess.run(["npm", "install", "--no-audit", "--no-fund", "--prefix", ROOT / "target/m6-tools",
                        "workerd@1.20261209.1"], check=True)
    return str(local)


class Failures(list):
    def expect(self, label, got, want):
        if got != want:
            self.append(f"{label}: got {short(got)}, expected {short(want)}")

    def check(self, label, condition, detail=""):
        if not condition:
            self.append(f"{label}{': ' + short(detail, 600) if detail else ''}")
        return bool(condition)

    def report(self, name):
        for failure in self:
            print(f"M10 FAIL {name}: {failure}")
        print(f"M10 {name}: {len(self)} failures")
        return 1 if self else 0


def short(value, limit=300):
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[:limit] + f"... ({len(text)} chars)"


# ---------------------------------------------------------------- the candidate

def build():
    """Build sheets/worker once (scripts/verify-m10.sh does it in the build step)."""
    if os.environ.get("M10_BUILT") == "1":
        return
    if not (WORKER / "package.json").exists():
        raise SystemExit("M10: sheets/worker/package.json does not exist (no hosted sessions Worker)")
    env = {**os.environ, "CARGO_TARGET_DIR": os.environ.get("CARGO_TARGET_DIR", str(ROOT / "target"))}
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], check=True, cwd=WORKER, env=env)
    subprocess.run(["npm", "run", "build"], check=True, cwd=WORKER, env=env)
    os.environ["M10_BUILT"] = "1"


def contract(dist=DIST):
    path = dist / "contract.json"
    return json.loads(path.read_text()) if path.exists() else None


def wrangler(dist=DIST):
    path = dist / "wrangler.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def stage(directory, *, dist=DIST, host=None, trap=False, compat=None):
    """Copy the dist modules and the gate's caller into `directory`; write config.capnp."""
    directory.mkdir(parents=True, exist_ok=True)
    modules = sorted(p.name for p in dist.iterdir() if p.suffix in (".mjs", ".wasm"))
    if "sheets.mjs" not in modules:
        raise SystemExit(f"M10: {dist}/sheets.mjs is missing")
    for name in modules:
        shutil.copy(dist / name, directory / name)
    for name in ("caller.mjs", "probe.mjs", "patch.mjs", "trap-entry.mjs"):
        shutil.copy(HERE / name, directory / name)
    config = wrangler(dist) if compat is None else compat
    date = config.get("compatibility_date") or WORKERD_DATE
    flags = config.get("compatibility_flags") or []

    def module_list(main):
        names = [main] + ([] if main == "sheets.mjs" else ["sheets.mjs"]) + [m for m in modules if m != "sheets.mjs"]
        if main == "trap-entry.mjs":
            names.insert(1, "patch.mjs")
        return ", ".join(f'(name = "{n}", {"wasm" if n.endswith(".wasm") else "esModule"} = embed "{n}")'
                         for n in names)

    flag_text = ", ".join(json.dumps(f) for f in flags)
    host_binding = ""
    if host is not None:
        (directory / "host.json").write_text(json.dumps(host, separators=(",", ":")))
        host_binding = ', (name = "HOST", text = embed "host.json")'
    control = ', (name = "CONTROL", service = (name = "sheets", entrypoint = "Control"))' if trap else ""
    text = f"""using W = import "/workerd/workerd.capnp";
const config :W.Config = (
  sockets = [(name = "http", address = "127.0.0.1:0", http = (), service = "caller")],
  services = [
    (name = "state", disk = (writable = true)),
    (name = "sheets", worker = (
      compatibilityDate = "{date}",
      compatibilityFlags = [{flag_text}],
      modules = [{module_list("trap-entry.mjs" if trap else "sheets.mjs")}],
      bindings = [(name = "WORKBOOKS", durableObjectNamespace = "WorkbookObject"){host_binding}],
      durableObjectNamespaces = [(className = "WorkbookObject", uniqueKey = "{UNIQUE}", enableSql = true)],
      durableObjectStorage = (localDisk = "state"))),
    (name = "probe", worker = (
      compatibilityDate = "{date}",
      compatibilityFlags = [{flag_text}],
      modules = [{module_list("probe.mjs")}])),
    (name = "caller", worker = (
      compatibilityDate = "{WORKERD_DATE}",
      modules = [(name = "caller.mjs", esModule = embed "caller.mjs")],
      bindings = [(name = "SHEETS", service = (name = "sheets", entrypoint = "Sheets")),
                  (name = "SHEETS_FETCH", service = "sheets"),
                  (name = "PROBE", service = "probe"){control}]))
  ]
);
"""
    (directory / "config.capnp").write_text(text)
    return directory


# ---------------------------------------------------------------- workerd

class Workerd:
    """One workerd process serving the staged directory, logging to `log`."""

    def __init__(self, directory, state=None, log=None):
        self.directory = directory
        self.state = state or directory / "state"
        self.log = log or directory / "workerd.log"
        self.proc = None
        self.url = None

    def start(self, timeout=90):
        self.state.mkdir(parents=True, exist_ok=True)
        read, write = os.pipe()
        sink = open(self.log, "ab", buffering=0)
        try:
            self.proc = subprocess.Popen([workerd_binary(), "serve", "config.capnp", "-d", f"state={self.state}",
                                          "--control-fd", str(write)], pass_fds=(write,), cwd=self.directory,
                                         stdout=sink, stderr=sink)
        finally:
            os.close(write)
            sink.close()
        with os.fdopen(read, "rb") as control:
            if not select.select([control], [], [], timeout)[0]:
                self.kill()
                raise RuntimeError("workerd did not bind: " + self.log.read_text(errors="replace")[-2000:])
            line = control.readline()
            if not line:
                self.proc.wait(timeout=10)
                raise RuntimeError("workerd exited: " + self.log.read_text(errors="replace")[-2000:])
            event = json.loads(line)
        self.url = f"http://127.0.0.1:{event['port']}/"
        return Bridge(self.url)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def kill(self):
        """SIGKILL: a crash, nothing flushed by the process itself."""
        if self.proc and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGKILL)
            self.proc.wait()

    def log_size(self):
        return self.log.stat().st_size if self.log.exists() else 0


@contextmanager
def running(directory, state=None, log=None):
    server = Workerd(directory, state, log)
    bridge = server.start()
    try:
        yield bridge, server
    finally:
        server.stop()


class Result:
    """One settled RPC as the caller Worker saw it."""

    def __init__(self, method, raw):
        self.method = method
        self.raw = raw
        self.resolved = raw.get("settled") == "resolved"
        self.outcome = raw.get("outcome") if self.resolved else None
        self.json = raw.get("json")
        self.ms = raw.get("ms")

    @property
    def ok(self):
        return isinstance(self.outcome, dict) and self.outcome.get("ok") is True

    @property
    def value(self):
        return self.outcome.get("value") if self.ok else None

    @property
    def code(self):
        if not isinstance(self.outcome, dict) or self.outcome.get("ok") is not False:
            return None
        return self.outcome.get("code")

    def describe(self):
        if not self.resolved:
            return f"{self.method} rejected: {self.raw.get('error', '')[:300]}"
        return f"{self.method} -> {short(self.outcome, 400)}"


class Bridge:
    def __init__(self, url, observer=None):
        self.url = url
        self.observer = observer

    def post(self, command, timeout=900):
        request = Request(self.url, method="POST", data=json.dumps(command).encode(),
                          headers={"content-type": "application/json"})
        try:
            with urlopen(request, timeout=timeout) as reply:
                return json.loads(reply.read())
        except HTTPError as error:
            raise RuntimeError(f"caller answered {error.code}: {error.read()[:500]!r}") from None

    def raw(self, method, args):
        result = Result(method, self.post({"op": "call", "method": method, "args": args}))
        if self.observer:
            self.observer.observe(method, result)
        return result

    def call(self, method, ctx, payload):
        return self.raw(method, [ctx, payload])

    def batch(self, calls):
        raws = self.post({"op": "batch", "calls": [{"method": m, "args": a} for m, a in calls]})
        results = [Result(m, r) for (m, _), r in zip(calls, raws, strict=True)]
        if self.observer:
            for result in results:
                self.observer.observe(result.method, result)
        return results

    def drop(self, method, args, timeout=60):
        return self.post({"op": "drop", "method": method, "args": args}, timeout=timeout)

    def detach(self, method, args, timeout=60):
        return self.post({"op": "detach", "method": method, "args": args}, timeout=timeout)

    def fetch(self, method, path):
        return self.post({"op": "fetch", "method": method, "path": path})

    def probe(self):
        return self.post({"op": "probe"})

    def control(self, method, *args):
        return self.post({"op": "control", "method": method, "args": list(args)})


# ---------------------------------------------------------------- contexts and values

def new_workbook():
    return "wb_" + secrets.token_hex(16)


def ctx(workbook, *, organization="org_alpha", canvas="cv_alpha", role="editor", actor=None, offset=0):
    return {"version": 1, "issuedAt": {"$now": offset}, "organization": organization, "canvas": canvas,
            "workbook": workbook, "actor": actor or {"kind": "person", "id": "user_dana", "label": "Dana"},
            "role": role}


def b(data):
    return {"$bytes": base64.b64encode(data).decode()}


def unbytes(value):
    return base64.b64decode(value["$bytes"]) if schema.is_bytes(value) else None


def number(hexbits):
    return ["number", hexbits]


def f64(x):
    import struct
    return struct.pack(">d", float(x)).hex()


# ---------------------------------------------------------------- envelope and contract checks

def envelope_problems(method, result, spec):
    """What is wrong with one settled call under the envelope (§2) and the contract (§8)."""
    if not result.resolved:
        return [f"{method}: the RPC rejected instead of resolving: {result.raw.get('error', '')[:200]}"]
    outcome = result.outcome
    if not isinstance(outcome, dict) or not isinstance(outcome.get("ok"), bool):
        return [f"{method}: not an outcome envelope: {short(outcome)}"]
    problems = []
    if outcome["ok"]:
        if set(outcome) != {"ok", "value"}:
            problems.append(f"{method}: a success has keys {sorted(outcome)}, expected ok and value")
        if spec and method in spec.get("methods", {}):
            root = {"$defs": spec.get("$defs", {})}
            found = schema.errors(outcome.get("value"), spec["methods"][method]["output"], root)
            if found:
                problems.append(f"{method}: value fails the contract's output schema: {found[:3]}")
        return problems
    keys = set(outcome)
    if not {"ok", "code", "message"} <= keys or keys - {"ok", "code", "message", "details"}:
        problems.append(f"{method}: a failure has keys {sorted(keys)}")
    code, message = outcome.get("code"), outcome.get("message")
    if not isinstance(code, str):
        return problems + [f"{method}: failure code {short(code)} is not a string"]
    if not isinstance(message, str) or not 0 < len(message) <= 1000:
        problems.append(f"{method}: {code} message must be a nonempty string of at most 1000 characters")
    details = outcome.get("details")
    if "details" in outcome and (not isinstance(details, dict) or schema.is_bytes(details)
                                 or any(k.startswith("$") for k in details)):
        problems.append(f"{method}: {code} details is not a plain object: {short(details)}")
        details = None
    if code == "EngineUnavailable" and not (isinstance(details, dict) and details.get("retryable") is True):
        problems.append(f"{method}: EngineUnavailable without details.retryable true")
    if code in SIZE_CODES:
        want = {"limit": SIZE_CODES[code], "max": LIMITS[SIZE_CODES[code]]}
        got = {k: (details or {}).get(k) for k in want}
        if got != want:
            problems.append(f"{method}: {code} details {short(details)} must include {want}")
    if spec:
        if code not in spec.get("errors", {}):
            problems.append(f"{method}: code {code} is not in the contract's errors")
        elif code not in spec.get("methods", {}).get(method, {}).get("errors", []):
            problems.append(f"{method}: code {code} is not in the contract's errors for {method}")
    return problems


class Observer:
    """Validates every outcome a step sees against the envelope and the contract."""

    def __init__(self, spec):
        self.spec = spec
        self.problems = []
        self.count = 0
        self.codes = {}

    def observe(self, method, result):
        self.count += 1
        if result.code:
            self.codes.setdefault(method, set()).add(result.code)
        for problem in envelope_problems(method, result, self.spec):
            if len(self.problems) < 50:
                self.problems.append(problem)

    def merge_into(self, failures):
        for problem in self.problems:
            failures.append(f"envelope/contract: {problem}")


def session(directory, *, host=HOST, trap=False, state=None, log=None, spec=None):
    """Stage and start one workerd; returns (bridge, server). Callers stop the server."""
    stage(directory, host=host, trap=trap)
    server = Workerd(directory, state, log)
    bridge = server.start()
    bridge.observer = Observer(spec if spec is not None else contract())
    return bridge, server


# ---------------------------------------------------------------- SQLite (after the process stopped)

def databases(state):
    return sorted(p for p in (state / UNIQUE).glob("*.sqlite") if p.name != "metadata.sqlite")


def readonly(path):
    """A closed-on-exit read-only connection (an open host connection leaves -wal/-shm behind)."""
    return closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True))


def edit(path, change):
    """Change a stopped object's SQLite from the host, then checkpoint and close, so the file
    workerd reopens holds the edit and no host -wal/-shm is left beside it."""
    with closing(sqlite3.connect(path)) as db:
        change(db)
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def tables(path):
    with readonly(path) as db:
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                 if not r[0].startswith(("_cf", "sqlite_"))]
        return {n: db.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}


def populated(path):
    """Tables of one object that hold at least one row."""
    return sorted(name for name, rows in tables(path).items() if rows)


def largest_value(path):
    biggest = (0, None)
    with readonly(path) as db:
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            if name.startswith(("_cf", "sqlite_")):
                continue
            columns = [r[1] for r in db.execute(f'PRAGMA table_info("{name}")')]
            for column in columns:
                (size,) = db.execute(f'SELECT COALESCE(MAX(LENGTH(CAST("{column}" AS BLOB))), 0) FROM "{name}"').fetchone()
                if size > biggest[0]:
                    biggest = (size, f"{name}.{column}")
    return biggest


def journal(path):
    """(seq, delta text) rows of one object's journal, in seq order."""
    with readonly(path) as db:
        return db.execute("SELECT seq, delta FROM journal ORDER BY seq").fetchall()


def wait_for_line(log, needle, start, timeout=60):
    """Byte offset just after the first line containing `needle` past `start`, or None."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = log.read_bytes()[start:] if log.exists() else b""
        at = data.find(needle)
        if at >= 0:
            end = data.find(b"\n", at)
            if end >= 0:
                return start + end + 1
        time.sleep(0.002)
    return None


def caller_alive(url):
    try:
        with urlopen(Request(url, method="GET"), timeout=5):
            return True
    except HTTPError:
        return True
    except (URLError, OSError):
        return False
