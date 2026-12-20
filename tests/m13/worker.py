"""M13 Worker leg (docs/contracts/m13.md §2.4): selected M13 histories through the real Worker in local
workerd (the deployed engine.wasm, its SQLite journal, receipts, snapshots every 64 rows and its cold
open: snapshot plus tail, lazy first and strict on a digest mismatch). After the history, and at its
middle, workerd restarts and the first engine read must answer the same grid and the same head as
before the restart: never EngineMismatch. D1 is an expected failure (tests/m13/expect.json): today its
cold open answers EngineMismatch, and the step fails if it stops doing so while still marked.

With --upgrade-from DIST (contract §2.5, the v2 digest of decision B) each blocking history also runs
its first half on DIST, a Worker build from before the v2 digest, and its second half on the candidate
over the same storage: the upgrade's cold open must reproduce the grid, keep every recorded digest,
change head.digest at most once with no change of value, and end where the candidate alone ends.

    python3 -B tests/m13/worker.py HISTORIES.json [--upgrade-from DIST]   (from gate.mjs --export)"""

import base64
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests/m12")]
from harness import Book, Failures, Workerd, build, contract, hooked, serving, short  # noqa: E402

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


def upgrade(h, tmp, old, middle, pure, failures, label):
    """Contract §2.5: the first half on the old build, the rest on the candidate, one storage."""
    base = Path(tmp) / ("upgrade_" + h["id"].replace("/", "_"))
    directory, state = base / "run", base / "state"
    hooked(directory, dist=old)
    with serving(directory, state=state, fresh=False, spec=contract(old)) as (bridge, _):
        book = Book(bridge)
        run(book, h["txs"][:middle])
        head, grid = observe(book)
        kept = recorded(book, head)
    with serving(directory, state=state) as (bridge, _):
        book.bridge = bridge
        first = book.call("read", {"ref": "Sheet1!A1"})
        if not first.ok:
            failures.append(f"{label}: the upgrade's cold open after tx {middle} answered {first.code or first.describe()}")
            return
        after_head, after_grid = observe(book)
        failures.expect(f"{label}: grid across the upgrade at tx {middle}", after_grid, grid)
        failures.expect(f"{label}: head tx across the upgrade", after_head["tx"], head["tx"])
        if after_head["digest"] not in (head["digest"], pure[0]["digest"]):
            failures.append(f"{label}: head.digest across the upgrade is neither the recorded {head['digest'][:12]} nor the candidate's {pure[0]['digest'][:12]}: {after_head['digest'][:12]}")
        failures.expect(f"{label}: digest at every tx up to {middle} after the upgrade", recorded(book, head), kept)
        run(book, h["txs"][middle:])
        end_head, end_grid = observe(book)
    failures.expect(f"{label}: head tx and digest after the upgrade and the tail", (end_head["tx"], end_head["digest"]), (pure[1]["tx"], pure[1]["digest"]))
    failures.expect(f"{label}: grid after the upgrade and the tail", end_grid, pure[2])
    code, cold_head, cold_grid = cold(directory, state, book)
    if code is not None:
        failures.append(f"{label}: the cold open after the upgraded history answered {code}")
    else:
        failures.expect(f"{label}: head and grid after the upgraded history's cold open", (cold_head, cold_grid), (end_head, end_grid))


class M13Failures(Failures):
    def report(self, name):
        for failure in self:
            print(f"M13 FAIL {name}: {failure}")
        print(f"M13 {name}: {len(self)} failures")
        return 1 if self else 0


def main():
    histories = json.loads(Path(sys.argv[1]).read_text())
    old = Path(sys.argv[sys.argv.index("--upgrade-from") + 1]).resolve() if "--upgrade-from" in sys.argv else None
    upgraded = 0
    failures = M13Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        for h in histories:
            base = Path(tmp) / h["id"].replace("/", "_")
            directory, state = base / "run", base / "state"
            expected = EXPECT["expected"].get(h["id"]) or EXPECT["expected"].get(h["family"])
            xfail = bool(expected and expected.get("status") == "expected-failure" and expected.get("mustFail"))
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
                code, head, grid = cold(directory, state, book)
                outcome.append((last, code, (head, grid), want))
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
            if old is not None and not mismatch and len(outcome) == 2 and h["family"] != "collisions":
                before = len(failures)
                pure = (outcome[0][3][0], outcome[1][3][0], outcome[1][3][1])
                upgrade(h, tmp, old, middle, pure, failures, label + " upgrade")
                upgraded += 1
                if len(failures) == before:
                    print(f"M13 worker ok {label}: upgrade from {old} at tx {middle} keeps every recorded digest and ends at the candidate's head")
    if old is not None:
        print(f"M13 worker: {upgraded} histories upgraded from {old}")
    return failures.report("worker")


if __name__ == "__main__":
    sys.exit(main())
