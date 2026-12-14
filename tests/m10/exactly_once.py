"""M10 E4: exactly-once apply over RPC (docs/contracts/m10.md §5, §10).

Concurrent duplicate and distinct keys, dropped and detached calls (unknown
outcomes), crashes after Apply and after JournalAppend, a kill right after a
reply, RequestMismatch, refused keys staying unused, create/open retries, and
an M7 trace of the session apply path checked by everystate against
spec/Receipt.cfg."""

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from common import (HOST, ROOT, Failures, Workerd, b, build, contract, ctx, databases, journal, new_workbook, stage,
                    wait_for_line, Observer)

TRACE = {**HOST, "m7_trace": True}
RESTART = {"load": HOST["load"], "edit": {"clock_ms": "1767225600000", "seed": "991"}, "m7_trace": True}
NATIVE = {"LoadApply", "LoadAppend", "Apply", "JournalAppend", "Ack", "Reuse", "Restart", "Snapshot"}
SEED = int(os.environ.get("M10_SEED", "0") or 0) or random.SystemRandom().randrange(1, 2**62)


def edit(key):
    return [{"ref": f"A{key}", "input": str(key)}]


def apply(key, edits=None):
    return {"requestId": key, "edits": edits if edits is not None else edit(key)}


class Run:
    """One staged directory whose state survives restarts and crashes."""

    def __init__(self, root, name, host=TRACE):
        self.directory = stage(root / name, host=host)
        self.state = self.directory / "state"
        self.server = None
        self.bridge = None
        self.observer = Observer(contract())

    def start(self, host=None):
        if host is not None:
            stage(self.directory, host=host)
        self.server = Workerd(self.directory, self.state)
        self.bridge = self.server.start()
        self.bridge.observer = self.observer
        return self.bridge

    def stop(self):
        self.server.stop()

    def kill(self):
        self.server.kill()

    def rows(self):
        paths = [p for p in databases(self.state) if journal_or_none(p)]
        if len(paths) != 1:
            raise AssertionError(f"expected one workbook database, found {len(paths)}")
        return [(seq, json.loads(delta)) for seq, delta in journal(paths[0])]


def journal_or_none(path):
    try:
        return journal(path)
    except Exception:  # noqa: BLE001 (no journal table yet)
        return None


def keyed_rows(rows):
    """{key: number of journal rows writing A<key> = key} over the edit rows (seq >= 2)."""
    counts = {}
    for seq, delta in rows[1:]:
        for item in delta.get("edits", []):
            ref, value = item.get("ref", ""), item.get("input")
            if ref.startswith("A") and ref[1:].isdigit() and value == ref[1:]:
                counts[int(ref[1:])] = counts.get(int(ref[1:]), 0) + 1
    return counts


def check_rows(failures, label, rows, keys):
    failures.expect(f"{label}: journal seq is contiguous from 1", [seq for seq, _ in rows], list(range(1, len(rows) + 1)))
    for seq, delta in rows[1:]:
        failures.check(f"{label}: row {seq} is an M8 delta of tx {seq - 1}",
                       isinstance(delta, dict) and delta.get("tx_id") == str(seq - 1) and delta.get("version") == 1,
                       delta)
    counts = keyed_rows(rows)
    failures.expect(f"{label}: one row per key", {k: counts.get(k, 0) for k in sorted(keys)}, {k: 1 for k in sorted(keys)})


def concurrency(failures, root):
    run = Run(root, "concurrency", host=HOST)
    bridge = run.start()
    workbook = new_workbook()
    try:
        failures.check("create", bridge.call("create", ctx(workbook), {}).ok)
        calls = [("apply", [ctx(workbook), apply(key)]) for key in (1, 2, 1, 2, 3, 1, 2, 3, 1, 4, 4, 1)]
        results = {}
        lock = threading.Lock()

        def wave(batch):
            got = bridge.batch(batch)
            with lock:
                for (_, args), result in zip(batch, got):
                    results.setdefault(args[1]["requestId"], []).append(result)

        threads = [threading.Thread(target=wave, args=(calls,)) for _ in range(3)]
        threads += [threading.Thread(target=wave, args=([("apply", [ctx(workbook), apply(5)])] * 4,)) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        txs = {}
        for key, copies in sorted(results.items()):
            texts = {r.json for r in copies}
            failures.check(f"concurrent copies of key {key} all succeed", all(r.ok for r in copies),
                           [r.describe() for r in copies if not r.ok][:2])
            failures.expect(f"concurrent copies of key {key} answer identical bytes", len(texts), 1)
            if copies[0].ok:
                txs[key] = copies[0].value["tx"]
        failures.expect("distinct keys get distinct transactions", sorted(int(t) for t in txs.values()), list(range(1, 6)))

        # A dropped call (the caller gave up) and a detached one (the reply was lost): unknown outcomes.
        bridge.drop("apply", [ctx(workbook), apply(6)])
        bridge.detach("apply", [ctx(workbook), apply(7)])
        retried = bridge.batch([("apply", [ctx(workbook), apply(key)]) for key in (6, 7, 6, 7, 6, 7)])
        failures.check("retries of an unknown outcome succeed", all(r.ok for r in retried),
                       [r.describe() for r in retried if not r.ok][:2])
        by_key = {}
        for key, result in zip((6, 7, 6, 7, 6, 7), retried):
            by_key.setdefault(key, set()).add(result.json)
        failures.expect("retries of an unknown outcome answer identical bytes", {k: len(v) for k, v in by_key.items()},
                        {6: 1, 7: 1})

        # The receipt outlives other edits and is independent of the retrying actor.
        first = bridge.call("apply", ctx(workbook), apply(1))
        bot = {"kind": "agent", "id": "agent_retry", "label": "Retry job"}
        again = bridge.call("apply", ctx(workbook, actor=bot, role="system"), apply(1))
        failures.expect("a retry by another actor returns the original bytes", again.json, first.json)
        who = bridge.call("lastEdited", ctx(workbook), {"ref": "A1"})
        failures.expect("a retry keeps the original actor", (who.value or {}).get("cells", [[{}]])[0][0].get("actor")
                        if who.ok and who.value["cells"][0][0] else who.describe(),
                        {"kind": "person", "id": "user_dana", "label": "Dana"})

        # Same key, different edits: refused, nothing written.
        mismatch = bridge.call("apply", ctx(workbook), apply(1, [{"ref": "A1", "input": "999"}]))
        failures.expect("a reused key with other edits", mismatch.code, "RequestMismatch")
        failures.expect("RequestMismatch for a reordered batch",
                        bridge.call("apply", ctx(workbook), apply(1, edit(1) + edit(1))).code, "RequestMismatch")

        # A refused key stays unused.
        refused = bridge.call("apply", ctx(workbook), apply(8, [{"ref": "A1:A2", "input": "1"}]))
        failures.expect("a refused apply", refused.code, "NotSingleCell")
        failures.check("its key then applies", bridge.call("apply", ctx(workbook), apply(8)).ok)
        failures.expect("request id 0", bridge.call("apply", ctx(workbook), apply(0, edit(9))).code, "InvalidRequest")
        failures.expect("request id 2^53", bridge.call("apply", ctx(workbook), apply(2**53, edit(9))).code, "InvalidRequest")
        failures.expect("request id 1.5", bridge.call("apply", ctx(workbook), {"requestId": 1.5, "edits": edit(9)}).code,
                        "InvalidRequest")
        failures.expect("request id as text", bridge.call("apply", ctx(workbook), {"requestId": "9", "edits": edit(9)}).code,
                        "InvalidRequest")
        failures.expect("no request id", bridge.call("apply", ctx(workbook), {"edits": edit(9)}).code, "InvalidRequest")
        largest = bridge.call("apply", ctx(workbook), {"requestId": 2**53 - 1, "edits": edit(9)})
        failures.check("request id 2^53-1", largest.ok, largest.describe())
    finally:
        run.stop()
    run.observer.merge_into(failures)
    rows = run.rows()
    check_rows(failures, "concurrency", rows, [1, 2, 3, 4, 5, 6, 7, 8, 9])
    failures.expect("concurrency: journal rows", len(rows), 10)


def creation(failures, root):
    run = Run(root, "creation", host=HOST)
    bridge = run.start()
    try:
        workbook = new_workbook()
        copies = bridge.batch([("create", [ctx(workbook), {}])] * 6)
        failures.check("concurrent creates succeed", all(r.ok for r in copies), [r.describe() for r in copies][:2])
        failures.expect("concurrent creates answer identical bytes", len({r.json for r in copies}), 1)
        failures.expect("a later create retry", bridge.call("create", ctx(workbook), {}).json, copies[0].json)
        failures.expect("open on a created workbook",
                        bridge.call("open", ctx(workbook), {"format": "csv", "bytes": b(b"1\n")}).code, "WorkbookExists")
        opened = new_workbook()
        data = (ROOT / "tests/m8/fixtures/revenue-v1.xlsx").read_bytes()
        first = bridge.call("open", ctx(opened), {"format": "xlsx", "bytes": b(data)})
        failures.check("open xlsx", first.ok, first.describe())
        failures.expect("an identical open retry", bridge.call("open", ctx(opened), {"format": "xlsx", "bytes": b(data)}).json,
                        first.json)
        other = (ROOT / "tests/m8/fixtures/revenue-v2.xlsx").read_bytes()
        failures.expect("open with other bytes", bridge.call("open", ctx(opened), {"format": "xlsx", "bytes": b(other)}).code,
                        "WorkbookExists")
        failures.expect("open as csv", bridge.call("open", ctx(opened), {"format": "csv", "bytes": b(data)}).code,
                        "WorkbookExists")
        failures.expect("create after open", bridge.call("create", ctx(opened), {}).code, "WorkbookExists")
        failures.expect("open xlsx head", (bridge.call("read", ctx(opened), {"ref": "A1"}).value or {}).get("tx"), "0")
    finally:
        run.stop()
    run.observer.merge_into(failures)
    counts = sorted(len(journal(p)) for p in databases(run.state) if journal_or_none(p))
    failures.expect("creation: one load row per created workbook", counts, [1, 1])


def crashes(failures, root):
    """Crash cut points: after Apply (before the commit) and after JournalAppend (before the reply)."""
    run = Run(root, "crashes")
    bridge = run.start()
    workbook = new_workbook()
    failures.check("create", bridge.call("create", ctx(workbook), {}).ok)
    keys = []
    for key, action in ((30, "Apply"), (31, "JournalAppend"), (32, "Apply"), (33, "JournalAppend")):
        mark = run.server.log_size()
        needle = f'"action":"{action}","state":{{"rid":{key},'.encode()
        thread = threading.Thread(target=lambda k=key: _quiet(bridge.call, "apply", ctx(workbook), apply(k)))
        thread.start()
        at = wait_for_line(run.server.log, needle, mark, timeout=120)
        run.kill()
        thread.join(timeout=60)
        failures.check(f"key {key}: the product logged {action} (m7_trace)", at is not None)
        bridge = run.start()
        retry = bridge.call("apply", ctx(workbook), apply(key))
        failures.check(f"key {key}: retry after a crash at {action}", retry.ok, retry.describe())
        twice = bridge.call("apply", ctx(workbook), apply(key))
        failures.expect(f"key {key}: second retry answers identical bytes", twice.json, retry.json)
        keys.append(key)
    # A kill right after a reply: the write was durable before the ack.
    for key in (40, 41, 42):
        done = bridge.call("apply", ctx(workbook), apply(key))
        run.kill()
        failures.check(f"key {key}: applied", done.ok, done.describe())
        bridge = run.start()
        read = bridge.call("read", ctx(workbook), {"ref": f"A{key}"})
        failures.expect(f"key {key}: acknowledged write after SIGKILL", (read.value or {}).get("values"),
                        [[["number", float_hex(key)]]])
        keys.append(key)
    # A burst of keyed writes killed at a seeded moment, then every key retried twice.
    rng = random.Random(SEED)
    burst = list(range(100, 130))
    holder = {}
    thread = threading.Thread(target=lambda: holder.update(r=_quiet(bridge.batch, [("apply", [ctx(workbook), apply(k)]) for k in burst])))
    thread.start()
    time.sleep(rng.uniform(0.0, 0.25))
    run.kill()
    thread.join(timeout=60)
    bridge = run.start()
    first = bridge.batch([("apply", [ctx(workbook), apply(k)]) for k in burst])
    second = bridge.batch([("apply", [ctx(workbook), apply(k)]) for k in burst])
    failures.check("burst: every key applies after the crash", all(r.ok for r in first),
                   [r.describe() for r in first if not r.ok][:2])
    failures.expect("burst: second retries answer identical bytes", [r.json for r in second], [r.json for r in first])
    keys += burst
    run.stop()
    run.observer.merge_into(failures)
    rows = run.rows()
    check_rows(failures, f"crashes (seed {SEED})", rows, keys)
    failures.expect(f"crashes (seed {SEED}): journal rows", len(rows), 1 + len(keys))


def float_hex(n):
    import struct
    return struct.pack(">d", float(n)).hex()


def _quiet(function, *args):
    try:
        return function(*args)
    except Exception as error:  # noqa: BLE001 (the process was killed under the call)
        return error


def conform(failures, root):
    """M7 capture over RPC: load, key 1 acked then timed out, key 3, crash, restart, retry key 1."""
    run = Run(root, "conform")
    bridge = run.start()
    log = run.server.log
    marks = []

    def observe(action, rid=0):
        marks.append((log.stat().st_size, {"action": action, "state": {"rid": rid, "tx": 0}}))

    workbook = new_workbook()
    failures.check("create", bridge.call("create", ctx(workbook), {}).ok)
    observe("Send", 1)
    one = bridge.call("apply", ctx(workbook), apply(1))
    observe("Timeout", 1)
    observe("Send", 3)
    bridge.call("apply", ctx(workbook), apply(3))
    run.stop()
    observe("Crash")
    bridge = run.start(host=RESTART)
    bridge.call("read", ctx(workbook), {"ref": "A1"})
    observe("Send", 1)
    retry = bridge.call("apply", ctx(workbook), apply(1))
    failures.expect("conform: the retry after a restart returns the original bytes", retry.json, one.json)
    time.sleep(0.5)
    run.stop()
    events = []
    raw = log.read_bytes()
    start = 0
    for end, marker in [*marks, (len(raw), None)]:
        for line in raw[start:end].splitlines():
            if line.startswith(b"M7 "):
                try:
                    native = json.loads(line[3:])
                except ValueError:
                    failures.append(f"conform: unparsable trace line {line[:200]!r}")
                    continue
                ok = (isinstance(native, dict) and native.keys() == {"action", "state"} and native["action"] in NATIVE
                      and isinstance(native["state"], dict) and native["state"].keys() == {"rid", "tx"}
                      and all(type(native["state"][k]) is int for k in ("rid", "tx")))
                if failures.check("conform: a well-formed M7 line", ok, native):
                    events.append(native)
        if marker is not None:
            events.append(marker)
        start = end
    actions = [(e["action"], e["state"]["rid"], e["state"]["tx"]) for e in events]
    failures.check("conform: the product logs M7 lines", any(a[0] in NATIVE for a in actions), actions)
    want = [("LoadApply", 0, 1), ("LoadAppend", 0, 1), ("Send", 1, 0), ("Apply", 1, 2), ("JournalAppend", 1, 2),
            ("Ack", 1, 2), ("Timeout", 1, 0), ("Send", 3, 0), ("Apply", 3, 3), ("JournalAppend", 3, 3), ("Ack", 3, 3),
            ("Crash", 0, 0), ("Restart", 0, 3), ("Send", 1, 0), ("Reuse", 1, 2), ("Ack", 1, 2)]
    failures.expect("conform: observed actions", actions, want)
    trace = root / "session.jsonl"
    trace.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events))
    checker = os.environ.get("M10_EVERYSTATE") or shutil.which("everystate") or str(
        ROOT / "target/m7-tools/node_modules/.bin/everystate")
    rc = subprocess.run([checker, "conform", "-trace", trace, "-config", "spec/Receipt.cfg", "spec/Workbook.tla"],
                        cwd=ROOT).returncode
    failures.expect("conform: everystate conform exit code", rc, 0)
    run.observer.merge_into(failures)


def main():
    failures = Failures()
    build()
    print(f"M10 exactly-once seed {SEED}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for part in (concurrency, creation, crashes, conform):
            before = len(failures)
            try:
                part(failures, root)
            except Exception as error:  # noqa: BLE001 (report and continue with the next part)
                failures.append(f"{part.__name__} stopped: {type(error).__name__}: {str(error)[:400]}")
            print(f"M10 exactly_once {part.__name__}: {len(failures) - before} failures")
    return failures.report("exactly_once")


if __name__ == "__main__":
    sys.exit(main())
