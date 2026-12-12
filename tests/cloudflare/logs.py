"""Workers Logs (observability telemetry query API) for the staging script; read-only."""
import json
import os
import time
import sys
import urllib.request

API = "https://api.cloudflare.com/client/v4/accounts/{}/workers/observability/telemetry/query"
SECRET_HEADERS = ("x-chiselkit-inspect",)


def query(frm, to, filters, limit=2000, offset=None):
    body = {"queryId": "chiselkit-staging-hunt", "timeframe": {"from": frm, "to": to}, "view": "events",
            "limit": limit, "parameters": {"filters": [
                {"key": "$workers.scriptName", "operation": "eq", "type": "string", "value": "chiselkit-staging-sheet"},
                *filters]}}
    if offset:
        body["offset"] = offset
    req = urllib.request.Request(API.format(os.environ["CLOUDFLARE_ACCOUNT_ID"]), data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.load(r)
    assert d["success"], d.get("errors")
    return d["result"].get("events", {}).get("events", [])


def scrub(e):
    h = (((e.get("$workers") or {}).get("event") or {}).get("request") or {}).get("headers") or {}
    for k in SECRET_HEADERS:
        if k in h:
            h[k] = "<redacted>"
    return e


def fetch_all(frm, to, filters, page=2000):
    """All events in [frm, to), walking time windows so no page is truncated."""
    out, stack = [], [(frm, to)]
    while stack:
        a, b = stack.pop()
        ev = query(a, b, filters, limit=page)
        if len(ev) >= page and b - a > 1:
            m = (a + b) // 2
            stack += [(a, m), (m, b)]
            continue
        out += [scrub(e) for e in ev]
    seen, uniq = set(), []
    for e in out:
        k = (e.get("$metadata") or {}).get("id")
        if k not in seen:
            seen.add(k)
            uniq.append(e)
    return uniq


def dump(frm, to, path):
    ev = fetch_all(frm, to, [{"key": "$metadata.message", "operation": "includes", "type": "string", "value": "M7 "}])
    with open(path, "w") as f:
        json.dump(ev, f)
    return len(ev)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "dump":
    print(dump(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]), "M7 log events")
elif __name__ == "__main__":
    import sys
    minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    now = int(time.time() * 1000)
    ev = query(now - minutes * 60_000, now, [{"key": "$metadata.message", "operation": "includes", "type": "string", "value": "M7 "}], limit=3)
    for e in ev:
        e = scrub(e)
        print(json.dumps({k: e[k] for k in e if k != "$workers"})[:1500])
        print(json.dumps({k: v for k, v in e["$workers"].items() if k != "event"})[:800])
