"""M13 Worker leg (docs/contracts/m13.md §2.4): selected M13 histories through the real Worker in local
workerd (the deployed engine.wasm, its SQLite journal, receipts, snapshots every 64 rows and its cold
open: snapshot plus tail, lazy first and strict on a digest mismatch). After the history, and at its
middle, workerd restarts and the first engine read must answer the same grid and the same head as
before the restart: never EngineMismatch. D1 is an expected failure (tests/m13/expect.json): today its
cold open answers EngineMismatch, and the step fails if it stops doing so while still marked.

    python3 -B tests/m13/worker.py HISTORIES.json   (written by node tests/m13/gate.mjs --export)"""

import base64
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests/m12")]
from harness import Book, Failures, Workerd, build, serving, short  # noqa: E402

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


class M13Failures(Failures):
    def report(self, name):
        for failure in self:
            print(f"M13 FAIL {name}: {failure}")
        print(f"M13 {name}: {len(self)} failures")
        return 1 if self else 0


def main():
    histories = json.loads(Path(sys.argv[1]).read_text())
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
    return failures.report("worker")


if __name__ == "__main__":
    sys.exit(main())
