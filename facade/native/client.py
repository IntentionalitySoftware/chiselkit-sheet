#!/usr/bin/env python3
"""Scripted MCP client (raw JSON-RPC over stdio) for facade-mcp-native.

usage: client.py <binary> <book.json> <app.facade.json> <journal.jsonl>
"""
import json, subprocess, sys, time, os

binary, book, facade, journal = sys.argv[1:5]
EXPECTED = ["set_growth_assumptions", "set_margin_assumptions", "set_discount_rate", "get_valuation", "explain_valuation"]
RAW = ["set_cell", "apply_batch", "get_cell", "cell_value", "set_user_input"]


class Session:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.p = subprocess.Popen([binary, "--book", book, "--facade", facade, "--journal", journal],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.n = 0
        r = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "m6-spike-client", "version": "0"}})
        self.server = r["result"]["serverInfo"]
        self.notify("notifications/initialized")

    def notify(self, method, params=None):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})}) + "\n")
        self.p.stdin.flush()

    def rpc(self, method, params):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("id") == self.n:
                return msg

    def call(self, name, args):
        return self.rpc("tools/call", {"name": name, "arguments": args})

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)


def show(label, msg):
    print(f"\n### {label}\n{json.dumps(msg.get('result', msg.get('error')), indent=1)[:1800]}")


if os.path.exists(journal):
    os.remove(journal)
s = Session()
listing = s.rpc("tools/list", {})
first_list_ms = (time.perf_counter() - s.t0) * 1000
names = [t["name"] for t in listing["result"]["tools"]]
assert names == EXPECTED, names
for raw in RAW:
    assert raw not in names
print("tools/list:", names, f"(spawn->first tools/list {first_list_ms:.1f} ms)")
json.dump(listing["result"], open(journal + ".tools.json", "w"), indent=1)

show("get_valuation", s.call("get_valuation", {}))
r = s.call("set_discount_rate", {"wacc_percent": 10})
assert r["result"]["isError"] is False and "value_per_share" in r["result"]["structuredContent"]["moved"]
show("set_discount_rate 10%", r)
r = s.call("set_growth_assumptions", {"revenue_growth": [0.15, 0.12, 0.1, 0.08, 0.06], "terminal_growth": 0.03})
assert r["result"]["isError"] is False
show("set_growth_assumptions", r)
r = s.call("set_margin_assumptions", {"ebit_margin": [0.2, 0.21, 0.22, 0.22, 0.22]})
assert r["result"]["isError"] is False
show("set_margin_assumptions", r)
r = s.call("explain_valuation", {"kpi": "value_per_share"})
assert r["result"]["isError"] is False
st = r["result"]["structuredContent"]
print("\n### explain_valuation value_per_share (cells omitted)")
print(json.dumps({k: v for k, v in st.items() if k != "cells"}, indent=1))

for raw in RAW:
    r = s.call(raw, {"sheet_id": 2, "row": 12, "col": 3, "input": "=1/0"})
    assert "error" in r and r["error"]["code"] == -32602, r
show("set_cell (raw)", s.call("set_cell", {"sheet_id": 2, "row": 12, "col": 3, "input": "=1/0"}))
r = s.call("set_discount_rate", {"wacc_percent": 45})
assert r["result"]["isError"] is True
show("set_discount_rate 45% (out of range)", r)
r = s.call("set_discount_rate", {"wacc_percent": 3})
assert r["result"]["isError"] is True
show("set_discount_rate 3% (constraint)", r)
r = s.call("set_growth_assumptions", {"revenue_growth": ["=Assumptions!C16*0", 0, 0, 0, 0]})
assert r["result"]["isError"] is True
show("formula injection attempt", r)

before = s.call("get_valuation", {})["result"]["structuredContent"]
lat = []
for i in range(110):
    t = time.perf_counter()
    r = s.call("set_discount_rate", {"wacc_percent": 8 + (i % 5) * 0.5})
    if i >= 10:
        lat.append((time.perf_counter() - t) * 1000)
lat.sort()
print(f"\nset_discount_rate round trip over stdio: p50 {lat[49]:.3f} ms p95 {lat[94]:.3f} ms (n=100)")
s.call("set_discount_rate", {"wacc_percent": 10})
before = s.call("get_valuation", {})["result"]["structuredContent"]
s.close()

s2 = Session()
after = s2.call("get_valuation", {})["result"]["structuredContent"]
assert after == before, (before, after)
lines = sum(1 for _ in open(journal))
print(f"restart: state restored from {lines} journaled deltas; get_valuation identical")
s2.close()
print("E2E OK")
