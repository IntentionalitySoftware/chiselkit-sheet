"""M9 §6.1 snapshots: a long DCF history cold-opens in bounded time and memory,
snapshots are chunked under the row limit, a corrupt snapshot falls back to a
full replay, and exactly-once (receipts, journal) is unchanged.

Without snapshots a 700-edit DCF journal takes ~28 s to cold-open on workerd
(CHIS-81 F2, CHIS-84 #4) and loops on eviction from ~250 rows."""

import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

from common import (HOST, ROW_LIMIT, Failures, build, call, databases, generate, largest_value, server, stage,
                    stats, tables)
from m6.scenario import author

EDITS = 700
KEYED = 20
RATES = (0.109375, 0.1171875, 0.125, 0.1328125, 0.140625)
COLD_OPEN_S = 6.0
SNAPSHOT_EVERY = 64
WASM_MIB = 96


def structured(body):
    return body["result"]["structuredContent"] if isinstance(body, dict) and "result" in body else body


def read_all(url, n=3):
    return [call(url, "read_valuation", {}) for _ in range(n)]


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        case, _ = author("dcf", 6001, False)
        code, error = generate(directory, case["book"], case["spec"])
        assert code == 0, error
        stage(directory)
        state = directory / "state"
        receipts = {}
        with server(directory, state) as url:
            for i in range(EDITS):
                rid = i + 1 if i < KEYED else None
                status, body, _ = call(url, "set_hurdle_rate", {"discount_rate": RATES[i % len(RATES)]}, rid=rid)
                if status != 200 or "result" not in body:
                    failures.append(f"edit {i + 1} failed: {status} {str(body)[:200]}")
                    break
                if rid:
                    receipts[rid] = body["result"]
            status, body, _ = call(url, "read_valuation", {})
            live = structured(body)
        db, = databases(state)
        stored = tables(db)
        failures.expect("journal rows", len(stored.get("journal", [])), EDITS + 1)
        failures.expect("receipts", len(stored.get("receipts", [])), KEYED)
        snaps = stored.get("snapshots", [])
        failures.check("a snapshot table `snapshots(tx, parts, value_digest, engine)` with rows", snaps,
                       sorted(stored))
        if snaps:
            newest = max(row[0] for row in snaps)
            failures.check(f"newest snapshot within {SNAPSHOT_EVERY} rows of the head", newest >= EDITS + 1 - SNAPSHOT_EVERY,
                           f"newest snapshot tx {newest}, head {EDITS + 1}")
        failures.check("snapshot parts in `snapshot_parts(tx, part, bytes)`", stored.get("snapshot_parts"), sorted(stored))
        size, where = largest_value(db)
        failures.check(f"every stored value <= {ROW_LIMIT} bytes", size <= ROW_LIMIT, f"{size} bytes in {where}")
        commitment = stored.get("state_commitment")

        log = directory / "cold.log"
        with server(directory, state, log=log) as url:
            reads = read_all(url)
            memory = stats(url)["memory_bytes"]
            status, body, _ = call(url, "set_hurdle_rate", {"discount_rate": RATES[4 % len(RATES)]}, rid=5)
            failures.expect("retry of acknowledged key 5 after a cold open", body.get("result") if isinstance(body, dict)
                            else body, receipts.get(5))
        cold, *_ = (seconds for _, _, seconds in reads)
        restarts = len(re.findall(r'"action":"Restart"', log.read_text(errors="replace")))
        print(f"M9 durable snapshots: {EDITS + 1} rows, cold open {cold:.1f} s, reads "
              f"{', '.join(f'{s:.2f}' for _, _, s in reads)} s, {restarts} Restart, WASM {memory / 2**20:.0f} MiB")
        failures.check(f"cold open of {EDITS + 1} DCF rows within {COLD_OPEN_S} s", cold <= COLD_OPEN_S, f"{cold:.1f} s")
        failures.expect("full replays for three reads after one restart", restarts, 1)
        failures.expect("values after the cold open", [structured(b) for _, b, _ in reads], [live] * 3)
        failures.check(f"WASM linear memory <= {WASM_MIB} MiB", memory <= WASM_MIB * 2**20, f"{memory / 2**20:.0f} MiB")
        after = tables(db)
        failures.expect("journal unchanged by the cold open and the retry", after.get("journal"), stored.get("journal"))
        failures.expect("state_commitment unchanged by the cold open", after.get("state_commitment"), commitment)

        with sqlite3.connect(db) as handle:
            try:
                corrupted = handle.execute(
                    "UPDATE snapshot_parts SET bytes = CAST(zeroblob(length(bytes)) AS BLOB)").rowcount
            except sqlite3.OperationalError as error:
                corrupted = f"no snapshot_parts table ({error})"
        failures.check("corrupted every snapshot part", isinstance(corrupted, int) and corrupted > 0, corrupted)
        with server(directory, state) as url:
            status, body, seconds = call(url, "read_valuation", {})
        failures.expect("a corrupt snapshot falls back to a full replay", (status, structured(body)), (200, live))
        final = tables(db)
        failures.expect("journal unchanged after the fallback", final.get("journal"), stored.get("journal"))
        failures.expect("state_commitment unchanged after the fallback", final.get("state_commitment"), commitment)
        failures.expect("receipts unchanged", final.get("receipts"), stored.get("receipts"))
    return failures.report("snapshots")


if __name__ == "__main__":
    sys.exit(main())
