"""Independent replay over stdio of the deployed workbooks' rows (read-only dumps).

For each workbook: (1) restore the full DO journal + receipts into a CLI journal and retry
every key: the CLI must return the DO receipt bytes and append nothing; a read must equal
the DO's last read. (2) For each keyed tx t, restore rows 1..t-1 only and send key t's
original call with the row's recorded clock/seed: the fresh result must equal the receipt.

usage: python3 replay.py BOOK [BOOK...]
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import cf

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "target/release/engine-facade-cli"
BUNDLE = {"dcf": "dcf", "fr": "freight-tariff"}
READ = {"dcf": "read_valuation", "fr": "read_network_invoice"}


class Stdio:
    def __init__(self, d, bundle, host):
        (d / "host.json").write_text(json.dumps(host))
        self.p = subprocess.Popen([CLI, "stdio", "--bundle", str(bundle), "--host", "host.json", "--journal", "journal.jsonl"],
                                  cwd=d, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.wire = 0

    def send(self, method, params):
        self.wire += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.wire, "method": method, "params": params},
                                      separators=(",", ":")).encode() + b"\n")
        self.p.stdin.flush()
        return self.p.stdout.readline().rstrip(b"\n")

    def close(self):
        self.p.kill()
        self.p.wait()


def cli_rows(dump, upto=None, drop_receipt_tx=None):
    rec = {r["tx"]: r for r in dump["receipts"]}
    out = []
    for j in dump["journal"][:upto]:
        row = json.loads(j["delta"])
        r = rec.get(j["seq"])
        if r and j["seq"] != drop_receipt_tx:
            row["receipt"] = {"request_id": r["request_id"], "result": r["result"]}
        out.append(json.dumps(row, separators=(",", ":")))
    return "".join(line + "\n" for line in out)


def calls(session):
    first = {}
    for g in session["groups"]:
        for rep in g["replies"]:
            c = rep["call"]
            if isinstance(c[0], int) and c[0] not in first and rep["result"] and '"isError"' not in rep["result"]:
                first[c[0]] = (c[1], c[2])
    return first


def last_read(session):
    for g in reversed(session["groups"]):
        for rep in g["replies"]:
            if rep["call"][0] == "read" and rep["result"]:
                return rep["result"]


def check(book):
    kind = book.split("-")[0]
    session = json.loads((cf.WORK / "sessions" / f"{book}.json").read_text())
    dump = json.loads((cf.WORK / "dumps" / f"{book}.json").read_text())
    bundle = cf.WORK / "bundles" / BUNDLE[kind] / "bundle.json"
    original = calls(session)
    bad = []
    host = {"load": {"clock_ms": 1, "seed": 1}, "edit": {"clock_ms": 2, "seed": 2}}
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        text = cli_rows(dump)
        (d / "journal.jsonl").write_text(text)
        s = Stdio(d, bundle, host)
        s.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "r", "version": "1"}})
        for r in dump["receipts"]:
            name, args = original[r["request_id"]]
            got = cf.raw_result(s.send("tools/call", {"name": name, "arguments": args,
                                                      "_meta": {cf.KEY: r["request_id"]}}))
            if got is None or got.decode() != r["result"]:
                bad.append(f"stdio retry of key {r['request_id']} != DO receipt")
        read = cf.raw_result(s.send("tools/call", {"name": READ[kind], "arguments": {}}))
        s.close()
        if (d / "journal.jsonl").read_text() != text:
            bad.append("stdio retries appended to the restored journal")
        lr = last_read(session)
        if lr is not None and read.decode() != lr:
            bad.append("stdio read after restore != DO's last read")
    for r in dump["receipts"]:
        tx = r["tx"]
        row = json.loads(dump["journal"][tx - 1]["delta"])
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "journal.jsonl").write_text(cli_rows(dump, upto=tx - 1))
            s = Stdio(d, bundle, {"load": {"clock_ms": 1, "seed": 1},
                                  "edit": {"clock_ms": row["clock_ms"], "seed": row["seed"]}})
            name, args = original[r["request_id"]]
            got = cf.raw_result(s.send("tools/call", {"name": name, "arguments": args, "_meta": {cf.KEY: r["request_id"]}}))
            s.close()
            fresh = [json.loads(x) for x in (d / "journal.jsonl").read_text().splitlines()]
            if got is None or got.decode() != r["result"]:
                bad.append(f"fresh stdio apply of key {r['request_id']} at tx {tx} != DO receipt bytes")
            if fresh[-1]["tx_id"] != tx or fresh[-1]["ops"] != row["ops"]:
                bad.append(f"fresh stdio apply of key {r['request_id']} wrote a different row than DO tx {tx}")
    return bad, len(dump["receipts"])


if __name__ == "__main__":
    for book in sys.argv[1:]:
        bad, n = check(book)
        print(book, "OK" if not bad else "FAIL", f"{n} receipts", bad)
