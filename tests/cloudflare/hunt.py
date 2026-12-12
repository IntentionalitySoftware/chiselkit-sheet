"""Model-sized M7 sessions against the deployed staging harness.

Each session is one fresh workbook (one Durable Object). Requests are grouped:
driver marks (Send/Timeout) before or after a group, and the group's requests,
which run concurrently when there is more than one. The product trace is joined
later from `wrangler tail` by the cf-ray of each request (see trace.py).
"""
import json
import threading
from pathlib import Path

import cf

SESSIONS = cf.WORK / "sessions"
OPS = {
    "dcf": {1: ("set_hurdle_rate", {"discount_rate": 0.1171875}),
            3: ("revise_cash_flows", {"tax_rate": 0.3, "growth_rate": 0.08}),
            2: ("select_discount_scenario", {"scenario": 7}),
            4: ("set_hurdle_rate", {"discount_rate": 0.140625})},
    "fr": {1: ("revise_lane_tariffs", {"fuel_rate": 0.244, "handling_fee": 16.12}),
           3: ("set_invoice_floor", {"minimum_charge": 450}),
           2: ("select_fuel_scenario", {"scenario": 5}),
           4: ("revise_lane_tariffs", {"fuel_rate": 0.2, "handling_fee": 15})},
}
READ = {"dcf": "read_valuation", "fr": "read_network_invoice"}


class Session:
    def __init__(self, book, model=True):
        self.book, self.kind = book, book.split("-")[0]
        self.path = SESSIONS / f"{book}.json"
        if self.path.exists():
            self.s = json.loads(self.path.read_text())
        else:
            self.s = {"book": book, "model": model, "groups": [], "wire": 1000}
        SESSIONS.mkdir(parents=True, exist_ok=True)

    def save(self):
        self.path.write_text(json.dumps(self.s, indent=1))

    def _wire(self):
        self.s["wire"] += 1
        return self.s["wire"]

    def group(self, calls, pre=(), post=(), note=""):
        """calls: list of (rid|None, name, arguments) or ("init",) / ("read",)."""
        out = [None] * len(calls)
        barrier = threading.Barrier(len(calls)) if len(calls) > 1 else None

        def run(i):
            c = calls[i]
            if barrier:
                barrier.wait(timeout=30)
            if c[0] == "init":
                status, data, rec = cf.init(self.book)
            elif c[0] == "read":
                status, data, rec = cf.call(self.book, self._wire(), READ[self.kind], {})
            else:
                rid, name, args = c
                status, data, rec = cf.call(self.book, self._wire(), name, args, rid)
            raw = cf.raw_result(data)
            out[i] = {"call": list(c), "status": status, "ray": rec["ray"], "ms": rec["ms"], "n": rec["n"],
                      "body": data.decode("utf-8", "replace"),
                      "result": raw.decode("utf-8") if raw is not None else None}

        threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        g = {"pre": [list(m) for m in pre], "replies": out, "post": [list(m) for m in post], "note": note}
        self.s["groups"].append(g)
        self.save()
        return out

    def keyed(self, *rids, pre=None, post=(), note=""):
        calls = [(rid, *OPS[self.kind][rid]) for rid in rids]
        pre = [("Send", rid) for rid in rids] if pre is None else pre
        return self.group(calls, pre=pre, post=post, note=note)

    def init(self, note="init"):
        return self.group([("init",)], note=note)

    def read(self, note="read"):
        return self.group([("read",)], note=note)
