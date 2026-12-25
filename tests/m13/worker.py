"""M13 Worker leg (docs/contracts/m13.md §2.4): selected M13 histories through the real Worker in local
workerd (the deployed engine.wasm, its SQLite journal, receipts, snapshots every 64 rows and its cold
open: snapshot plus tail, lazy first and strict on a digest mismatch). After the history, and at its
middle, workerd restarts and the first engine read must answer the same grid and the same head as
before the restart: never EngineMismatch. D1 is an expected failure (tests/m13/expect.json): today its
cold open answers EngineMismatch, and the step fails if it stops doing so while still marked.

A cold open of a store with a snapshot must use it: with every journal row from the base up to the
snapshot made unreadable, it still reproduces head and grid (a snapshot it wrongly rejects would
replay the whole journal: the same values, but a cold open that grows with the journal).

With --upgrade-from DIST, repeatable (contract §2.5, the v2 digest of decision B), each blocking
history also runs its first half on DIST, a Worker build from before the v2 digest, and its second
half on the candidate over the same storage, and a history long enough also does so with only its
last rows on the candidate, so the candidate opens a snapshot DIST wrote. Across the upgrade: the
cold open reproduces the grid and the recorded head.digest (opening changes nothing), digest({at})
keeps every recorded string, the rows the candidate writes record exactly the candidate's own
digests and digest_version 2 beside the earlier rows' 1, and the end equals the candidate run alone.
Then the rollback sheets/worker/RELEASES.md describes: DIST opens a store the candidate only opened,
answers EngineMismatch on one it wrote to, opens that one with HOST migrate ["engine"], and the
candidate opens the migrated store again.

    python3 -B tests/m13/worker.py HISTORIES.json [--upgrade-from DIST]...   (from gate.mjs --export)"""

import base64
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests/m12")]
from harness import EMPTY, HOST, Book, Failures, Grid, Workerd, build, contract, databases, edit, hooked, readonly, serving, short, tables  # noqa: E402

EXPECT = json.loads((HERE / "expect.json").read_text())


def payload(tx, book):
    extra = {"diffLimit": tx["diffLimit"]} if "diffLimit" in tx else {}
    if tx["op"] == "import":
        return "importCsv", {"requestId": book.next_key(), "ref": tx["ref"],
                             "bytes": {"$bytes": base64.b64encode(tx["csv"].encode()).decode()}, **extra}
    return "apply", {"requestId": book.next_key(), "edits": tx["entries"], **extra}


def observe(book):
    """head (from storage) and the whole grid (an engine read, which opens the session)."""
    return book.head(), book.grid()


def cold(directory, state, book):
    """The first engine call after a workerd restart: a cold open from the journal and snapshots."""
    server = Workerd(directory, state)
    bridge = server.start()
    try:
        book.bridge = bridge
        first = book.call("read", {"ref": "Sheet1!A1"})
        if not first.ok:
            return first.code or first.describe(), None, None
        head, grid = observe(book)
        return None, head, grid
    finally:
        server.stop()


def run(book, txs):
    refused = 0
    for tx in txs:
        method, body = payload(tx, book)
        if not book.call(method, body).ok:
            refused += 1
    return refused


def recorded(book, head):
    """digest({at}) for every tx up to the head: the strings the journal recorded."""
    out = []
    for at in range(int(head["tx"]) + 1):
        result = book.call("digest", {"at": str(at)})
        out.append(result.value["digest"] if result.ok else result.code)
    return out


def store(state):
    """The workbook's SQLite file (the one object of the state that has a journal)."""
    [path] = [p for p in databases(state) if "journal" in tables(p)]
    return path


def stored(state):
    """The store's digest labels: (identity digest_version, {seq: digests version}, {tx: snapshot version}, newest snapshot tx)."""
    with readonly(store(state)) as db:
        def rows(table, key):
            columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
            if not columns:
                return {}
            version = "digest_version" if "digest_version" in columns else "1"
            return dict(db.execute(f"SELECT {key}, {version} FROM {table}").fetchall())
        identity = list(rows("identity", "tx").values())
        snapshots = rows("snapshots", "tx")
        return (identity[0] if identity else None), rows("digests", "seq"), snapshots, max(snapshots, default=None)


def snapshot_used(directory, state, book, want, tmp, failures, label):
    """A cold open that has a snapshot replays only the rows after it: with the journal rows from the
    base up to the snapshot unreadable, it must still reproduce head and grid (on a copy of the store)."""
    snap = stored(state)[3]
    if snap is None or snap < 2:
        return False
    copy = Path(tmp) / "snapshot-check"
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(state, copy)
    edit(store(copy), lambda db: db.execute("UPDATE journal SET delta = 'unreadable' WHERE seq > 1 AND seq <= ?", (snap,)))
    code, head, grid = cold(directory, copy, book)
    shutil.rmtree(copy, ignore_errors=True)
    SNAPSHOT_OPENS.append(label)
    if code is not None:
        failures.append(f"{label}: the cold open did not use the snapshot at journal row {snap}: with the rows before it unreadable it answered {code}")
    else:
        failures.expect(f"{label}: head and grid from the snapshot at journal row {snap} and its tail", (head, grid), want)
    return True


def upgrade(h, tmp, old, split, pure, failures, label):
    """Contract §2.5: the rows before `split` on the old build, the rest on the candidate, one storage;
    then the rollback to the old build that sheets/worker/RELEASES.md describes."""
    base = Path(tmp) / ("upgrade_" + h["id"].replace("/", "_"))
    shutil.rmtree(base, ignore_errors=True)
    directory, state, opened = base / "run", base / "state", base / "opened"
    hooked(directory, dist=old)
    with serving(directory, state=state, fresh=False, spec=contract(old)) as (bridge, _):
        book = Book(bridge)
        run(book, h["txs"][:split])
        head, grid = observe(book)
        kept = recorded(book, head)
    last_old = int(head["tx"]) + 1
    with serving(directory, state=state) as (bridge, _):
        book.bridge = bridge
        first = book.call("read", {"ref": "Sheet1!A1"})
        if not first.ok:
            failures.append(f"{label}: the upgrade's cold open after tx {split} answered {first.code or first.describe()}")
            return
        after_head, after_grid = observe(book)
        failures.expect(f"{label}: grid across the upgrade at tx {split}", after_grid, grid)
        failures.expect(f"{label}: head across the upgrade (opening changes neither tx nor digest)", after_head, head)
        failures.expect(f"{label}: digest at every tx up to {split} after the upgrade", recorded(book, head), kept)
    snapshot_used(directory, state, book, (head, grid), base, failures, label + ": the upgrade's cold open")
    shutil.copytree(state, opened)
    with serving(directory, state=state) as (bridge, _):
        book.bridge = bridge
        run(book, h["txs"][split:])
        end_head, end_grid = observe(book)
        digests = recorded(book, end_head)
    failures.expect(f"{label}: head tx and digest after the upgrade and the tail", (end_head["tx"], end_head["digest"]), (pure["head"]["tx"], pure["head"]["digest"]))
    failures.expect(f"{label}: grid after the upgrade and the tail", end_grid, pure["grid"])
    # head.digest changes at the first row the candidate writes: the old rows keep their strings, the
    # candidate's rows record what the candidate alone records for the same states
    failures.expect(f"{label}: digest({{at}}) after the tail: the old build's strings, then the candidate's own", digests, kept + pure["digests"][len(kept):])
    identity, rows, snaps, _ = stored(state)
    failures.expect(f"{label}: identity.digest_version after the tail", identity, 2)
    failures.expect(f"{label}: digests.digest_version by journal row (1 up to row {last_old}, then 2)", rows, {seq: 1 if seq <= last_old else 2 for seq in rows})
    failures.expect(f"{label}: snapshots.digest_version", snaps, {tx: 1 if tx <= last_old else 2 for tx in snaps})
    code, cold_head, cold_grid = cold(directory, state, book)
    if code is not None:
        failures.append(f"{label}: the cold open after the upgraded history answered {code}")
        return
    failures.expect(f"{label}: head and grid after the upgraded history's cold open", (cold_head, cold_grid), (end_head, end_grid))
    snapshot_used(directory, state, book, (end_head, end_grid), base, failures, label + ": the cold open after the tail")
    # rollback (RELEASES.md): the old build opens a store the candidate only opened, unchanged ...
    hooked(directory, dist=old)
    code, back_head, back_grid = cold(directory, opened, book)
    if code is not None:
        failures.append(f"{label}: rollback: the old build's cold open of a store the candidate only opened answered {code}")
    else:
        failures.expect(f"{label}: rollback: head and grid of a store the candidate only opened", (back_head, back_grid), (head, grid))
    # ... answers EngineMismatch on one the candidate wrote to ...
    code, _, _ = cold(directory, state, book)
    if code != "EngineMismatch":
        failures.append(f"{label}: rollback: the old build's cold open of a store the candidate wrote answered {code or 'its head'}, not EngineMismatch")
    # ... opens it with migrate ["engine"], re-recording the head's digest in v1 ...
    hooked(directory, dist=old, host={**HOST, "migrate": ["engine"]})
    code, mig_head, mig_grid = cold(directory, state, book)
    if code is not None:
        failures.append(f"{label}: rollback: the old build with migrate [\"engine\"] answered {code}")
        return
    older = rollback_values(h, old)
    if older is None:
        failures.expect(f"{label}: rollback with migrate: grid and head tx", (mig_grid, mig_head["tx"]), (end_grid, end_head["tx"]))
    else:
        failures.expect(f"{label}: rollback with migrate: head tx", mig_head["tx"], end_head["tx"])
        failures.expect(f"{label}: rollback with migrate: the old build's values (expect.json digest.rollbackValues)",
                        older_values(mig_grid, end_grid, older), [])
    if mig_head["digest"] == end_head["digest"]:
        failures.append(f"{label}: rollback with migrate: head.digest kept the candidate's v2 string")
    failures.expect(f"{label}: rollback with migrate: identity.digest_version", stored(state)[0], 1)
    # ... and the candidate opens the migrated store again, digest unchanged
    hooked(directory)
    code, fwd_head, fwd_grid = cold(directory, state, book)
    if older is not None:
        # ... unless the old build recorded other values: then EngineMismatch until migrate again,
        # which records the candidate's values (RELEASES.md, chiselkit-sheet#30 notes)
        if code != "EngineMismatch":
            failures.append(f"{label}: roll forward after a rollback that recorded the old build's values answered {code or 'its head'}, not EngineMismatch")
        hooked(directory, host={**HOST, "migrate": ["engine"]})
        code, fwd_head, fwd_grid = cold(directory, state, book)
        if code is not None:
            failures.append(f"{label}: roll forward with migrate after that rollback answered {code}")
        else:
            failures.expect(f"{label}: roll forward with migrate after that rollback: grid and head tx", (fwd_grid, fwd_head["tx"]), (end_grid, end_head["tx"]))
    elif code is not None:
        failures.append(f"{label}: roll forward after the migrated rollback answered {code}")
    else:
        failures.expect(f"{label}: roll forward after the migrated rollback: head and grid", (fwd_head, fwd_grid), (mig_head, mig_grid))


def rollback_values(h, old):
    """expect.json digest.rollbackValues: the cells an old build records differently on a migrated rollback."""
    entry = EXPECT.get("digest", {}).get("rollbackValues", {}).get(h["id"])
    commit = commit_of(old)
    if entry and any(full.startswith(commit) for full in entry["olds"]):
        return entry["display"]
    return None


def older_values(got, want, display):
    """What differs from the stated old-build values: every listed Sheet1 cell shows its display text
    ("" for an empty cell), and every other cell equals the candidate's."""
    if not isinstance(got, Grid) or not isinstance(want, Grid):
        return [f"grid: {got!r}"]
    listed = {(1, int(ref[1:]), ord(ref[0]) - 64): text for ref, text in display.items()}
    out = []
    for key in sorted(set(got.cells) | set(want.cells)):
        state = got.cells.get(key, EMPTY)
        if key in listed:
            shown = state[3] if state != EMPTY else ""
            if (shown or "") != listed[key]:
                out.append(f"cell {key}: shows {shown!r}, expected {listed[key]!r}")
        elif state != want.cells.get(key, EMPTY):
            out.append(f"cell {key}: {short(list(state), 200)} vs the candidate's {short(list(want.cells.get(key, EMPTY)), 200)}")
    if (got.sheets, got.names) != (want.sheets, want.names):
        out.append("tabs or names differ")
    return out


LIMIT_SNAPSHOT = 64
SNAPSHOT_OPENS = []


def xfail_of(h):
    expected = EXPECT["expected"].get(h["id"]) or EXPECT["expected"].get(h["family"])
    return bool(expected and expected.get("status") == "expected-failure" and expected.get("mustFail"))


def commit_of(dist):
    """The commit a Worker build's checkout is at (its dist is <checkout>/sheets/worker/dist)."""
    out = subprocess.run(["git", "-C", str(dist), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    return out.stdout.strip() or str(dist)


class M13Failures(Failures):
    def report(self, name):
        for failure in self:
            print(f"M13 FAIL {name}: {failure}")
        print(f"M13 {name}: {len(self)} failures")
        return 1 if self else 0


def main():
    histories = json.loads(Path(sys.argv[1]).read_text())
    olds = [Path(sys.argv[i + 1]).resolve() for i, a in enumerate(sys.argv) if a == "--upgrade-from"]
    upgraded = 0
    failures = M13Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        for h in histories:
            base = Path(tmp) / h["id"].replace("/", "_")
            directory, state = base / "run", base / "state"
            expected = EXPECT["expected"].get(h["id"]) or EXPECT["expected"].get(h["family"])
            xfail = xfail_of(h)
            middle = h["setup"] + (len(h["txs"]) - h["setup"]) // 2
            refused, book, outcome = 0, None, []
            for first, last in ((0, middle), (middle, len(h["txs"]))):
                if first == last:
                    continue
                with serving(directory, state=state, fresh=first == 0) as (bridge, server):
                    if book is None:
                        book = Book(bridge)
                    book.bridge = bridge
                    for tx in h["txs"][first:last]:
                        method, body = payload(tx, book)
                        if not book.call(method, body).ok:
                            refused += 1
                    want = observe(book)
                    digests = recorded(book, want[0]) if olds and want[0] else None
                code, head, grid = cold(directory, state, book)
                outcome.append((last, code, (head, grid), want))
                if code is None and not xfail_of(h):
                    snapshot_used(directory, state, book, want, base, failures, f"{h['id']} cold open after tx {last}")
            label = f"{h['id']} ({len(h['txs'])} tx, {refused} refused)"
            mismatch = [(at, code) for at, code, got, want in outcome if code is not None or got != want]
            if xfail:
                codes = [code for _, code in mismatch]
                if codes and all(c == "EngineMismatch" for c in codes):
                    print(f"M13 worker expected-failure {label}: cold open after tx {[at for at, _ in mismatch]} answers EngineMismatch ({expected['flips']})")
                elif not mismatch:
                    failures.append(f"{label}: XPASS, every cold open reproduces the workbook; set its status to blocking in tests/m13/expect.json")
                else:
                    failures.append(f"{label}: expected EngineMismatch on cold open, got {short(mismatch)}")
                continue
            for at, code, got, want in outcome:
                if code is not None:
                    failures.append(f"{label}: the cold open after tx {at} answered {code}")
                else:
                    failures.expect(f"{label}: head and grid after the cold open at tx {at}", got, want)
            if not mismatch:
                print(f"M13 worker ok {label}: cold opens after tx {[o[0] for o in outcome]} reproduce head and grid")
            if olds and not mismatch and len(outcome) == 2 and h["family"] != "collisions":
                pure = {"head": outcome[1][3][0], "grid": outcome[1][3][1], "digests": digests}
                # a long history also upgrades late, so the candidate opens a snapshot the old build wrote
                late = len(h["txs"]) - 4
                splits = [middle] + ([late] if late > LIMIT_SNAPSHOT + 1 and late != middle else [])
                for old in olds:
                    name = commit_of(old)
                    for split in splits:
                        before = len(failures)
                        upgrade(h, tmp, old, split, pure, failures, f"{label} upgrade from {name} at tx {split}")
                        upgraded += 1
                        if len(failures) == before:
                            print(f"M13 worker ok {label}: upgrade from {name} at tx {split} keeps every recorded digest, changes head.digest at the first write, ends at the candidate's head; rollback as RELEASES.md says")
    print(f"M13 worker: {len(SNAPSHOT_OPENS)} cold opens shown to start from their snapshot ({', '.join(SNAPSHOT_OPENS)})")
    for old in olds:
        print(f"M13 worker: upgraded from {commit_of(old)} ({old})")
    if olds:
        print(f"M13 worker: {upgraded} upgrades")
    return failures.report("worker")


if __name__ == "__main__":
    sys.exit(main())
