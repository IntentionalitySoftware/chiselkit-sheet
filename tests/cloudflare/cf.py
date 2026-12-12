"""Raw-byte MCP client for the deployed staging harness, with a hard request cap."""
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE = os.environ.get("CF_BASE", "https://chiselkit-staging-sheet.intentionalitysoft.workers.dev")
WORK = Path(os.environ.get("CF_WORK", Path.home() / ".capy/work/h4"))
CAP = int(os.environ.get("CF_CAP", "950"))
KEY = "chiselkit.dev/requestId"
LOG = WORK / "requests.jsonl"


def _count():
    return sum(1 for _ in LOG.open()) if LOG.exists() else 0


def post(book, payload, headers=None, timeout=120):
    """One HTTP request; every attempt (success or not) is logged and counted against CAP."""
    n = _count()
    if n >= CAP:
        raise SystemExit(f"request cap reached: {n} >= {CAP}")
    body = payload if isinstance(payload, bytes) else json.dumps(payload, separators=(",", ":")).encode()
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
         "User-Agent": "chiselkit-staging-hunt/1"}
    h.update(headers or {})
    t0 = time.time()
    status, data, err, ray = None, b"", None, None
    try:
        with urlopen(Request(f"{BASE}/mcp/{book}", data=body, headers=h), timeout=timeout) as r:
            status, data, ray = r.status, r.read(), r.headers.get("cf-ray")
    except HTTPError as e:
        status, data, ray = e.code, e.read(), e.headers.get("cf-ray")
    except (URLError, TimeoutError, OSError) as e:
        err = repr(e)
    t1 = time.time()
    rec = {"n": n + 1, "book": book, "t0": t0, "t1": t1, "ms": round((t1 - t0) * 1000, 1), "status": status, "ray": (ray or "").split("-")[0],
           "req": body.decode() if not headers or "x-chiselkit-inspect" not in h else "<inspect>",
           "resp": data.decode("utf-8", "replace") if len(data) < 20000 else f"<{len(data)} bytes>", "err": err}
    with LOG.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    return status, data, rec


INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "cf-hunt", "version": "1"}}}


def call(book, wire, name, arguments, rid=None):
    params = {"name": name, "arguments": arguments}
    if rid is not None:
        params["_meta"] = {KEY: rid}
    return post(book, {"jsonrpc": "2.0", "id": wire, "method": "tools/call", "params": params},
                {"MCP-Protocol-Version": "2025-06-18"})


def init(book):
    return post(book, INIT)


def raw_result(data):
    """The exact bytes of the top-level 'result' member (as in tests/m7/adversarial.py)."""
    i = data.find(b'"result":')
    if i < 0 or not data.startswith(b'{"jsonrpc"'):
        return None
    return data[i + len(b'"result":'):data.rindex(b"}")]


def inspect(book):
    token = (WORK / "inspect.token").read_text().strip()
    status, data, _ = post(book, b"{}", {"x-chiselkit-inspect": token})
    assert status == 200, (status, data[:300])
    return json.loads(data)
