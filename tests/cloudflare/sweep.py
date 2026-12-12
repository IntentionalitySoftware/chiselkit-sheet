"""After the final redeploy: retry every acknowledged key of every workbook and compare the raw
result bytes to the first acknowledgement; then require the journal and receipts unchanged.

usage: python3 sweep.py BOOK [BOOK...]
"""
import json
import sys

import cf
from replay import calls


def acked(session):
    out = {}
    for g in session["groups"]:
        for rep in g["replies"]:
            c = rep["call"]
            if isinstance(c[0], int) and rep["result"] and '"isError"' not in rep["result"]:
                out.setdefault(c[0], rep["result"])
    return out


for book in sys.argv[1:]:
    session = json.loads((cf.WORK / "sessions" / f"{book}.json").read_text())
    before = json.loads((cf.WORK / "dumps" / f"{book}.json").read_text())
    first, original = acked(session), calls(session)
    bad = []
    wire = 9000
    for rid in sorted(first):
        wire += 1
        name, args = original[rid]
        status, data, _ = cf.call(book, wire, name, args, rid)
        raw = cf.raw_result(data)
        if raw is None or raw.decode() != first[rid]:
            bad.append(f"key {rid}: retry bytes differ ({status})")
    after = cf.inspect(book)
    for k in ("journal", "receipts", "commitment"):
        if after[k] != before[k]:
            bad.append(f"{k} changed by retries")
    print(book, "OK" if not bad else "FAIL", f"{len(first)} keys retried", bad, flush=True)
