"""Exercise both verdicts of the checker independently of candidate output."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile


SPEC = Path("spec/Workbook.tla")
M6 = "spec/Workbook.cfg"
M7 = "spec/Receipt.cfg"
DOUBLE = "tests/m7/double-apply.jsonl"


def check(code, status, *args, name=None):
    p = subprocess.run([sys.argv[1], *args], capture_output=True, text=True, timeout=120)
    d = json.loads(p.stdout.splitlines()[-1])
    if (p.returncode, d["status"]) != (code, status) or (name and d.get("name") != name):
        raise AssertionError((args, p.returncode, p.stdout[-2000:], p.stderr))
    print(f"{status} ({p.returncode}) {name or ''}".rstrip())
    return d


def conform(code, status, trace, cfg=M7, **kw):
    return check(code, status, "conform", "-json", "-trace", trace, "-config", cfg, SPEC, **kw)


def main():
    check(12, "invariant", "-json", "-config", M6, SPEC, name="ExactlyOnceApply")
    conform(12, "invariant", DOUBLE, M6, name="ExactlyOnceApply")
    conform(20, "mismatch", DOUBLE)
    with tempfile.TemporaryDirectory() as tmp:
        trace = Path(tmp) / "control.jsonl"

        def record(events):
            trace.write_text("".join(json.dumps({"action": a, "state": {"rid": r, "tx": t}}) + "\n"
                                     for a, r, t in events))
            return trace

        load = [("LoadApply", 0, 1), ("LoadAppend", 0, 1)]
        sends = [("Send", 1, 0), ("Send", 3, 0)]
        first = [("Apply", 3, 2), ("JournalAppend", 3, 2), ("Ack", 3, 2)]
        crash = [("Crash", 0, 0), ("Restart", 0, 2)]
        # A committed-but-unanswered call and another agent's surviving in-flight delivery.
        good = load + sends + first[:2] + crash + [("Timeout", 3, 0), ("Send", 3, 0),
                ("Apply", 1, 3), ("JournalAppend", 1, 3), ("Ack", 1, 3),
                ("Reuse", 3, 2), ("Ack", 3, 2)]
        conform(0, "conforms", record(good))
        conform(20, "mismatch", record(good[:-1] + [("Ack", 3, 3)]))
        conform(20, "mismatch", record(load + sends + [first[0], first[2]]))
        conform(20, "mismatch", record(load + sends + first + [("Crash", 0, 0), ("Restart", 0, 1)]))
        conform(0, "conforms", record(load + sends + first[:1] + [("Crash", 0, 0), ("Restart", 0, 1)]))
        conform(0, "conforms", record(load[:1] + [("Crash", 0, 0)] + load))
        # In-process reopen with no driver Crash: idle eviction, aborted commits.
        conform(0, "conforms", record(load + sends + first + [("Restart", 0, 2)]
                                      + [("Apply", 1, 3), ("JournalAppend", 1, 3), ("Ack", 1, 3)]))
        # The aborted copy is consumed and answered with an error; only a retry reapplies.
        conform(20, "mismatch", record(load + sends + first[:1] + [("Restart", 0, 1)] + first))
        conform(0, "conforms", record(load + sends + first[:1] + [("Restart", 0, 1), ("Timeout", 3, 0),
                                      ("Send", 3, 0)] + first))
        conform(0, "conforms", record(load[:1] + load))
        conform(20, "mismatch", record(load + sends + first[:2] + [("Restart", 0, 2)]))
        conform(20, "mismatch", record(load + sends + first[:1] + [("Restart", 0, 2)]))
        conform(20, "mismatch", record(load + sends + first + [("Restart", 0, 3)]))
        # Crash after the commit landed but before JournalAppend was logged.
        landed = load + sends + first[:1] + [("Crash", 0, 0), ("Restart", 0, 2)]
        conform(0, "conforms", record(landed + [("Timeout", 3, 0), ("Send", 3, 0), ("Reuse", 3, 2),
                                                ("Ack", 3, 2)]))
        conform(20, "mismatch", record(load + sends + first[:1] + [("Crash", 0, 0), ("Restart", 0, 3)]))
        conform(20, "mismatch", record(landed + [("Timeout", 3, 0), ("Send", 3, 0), ("Apply", 3, 3)]))
        conform(20, "mismatch", record(load + sends + first[:2] + [("Crash", 0, 0), ("Restart", 0, 1)]))
        # M9 snapshots: a checkpoint of the committed head, then a reopen from it.
        conform(0, "conforms", record(load + sends + first + [("Snapshot", 0, 2), ("Restart", 0, 2),
                                      ("Apply", 1, 3), ("JournalAppend", 1, 3), ("Ack", 1, 3)]))
        conform(0, "conforms", record(load + sends + first[:2] + [("Snapshot", 0, 2), ("Ack", 3, 2)]))
        conform(20, "mismatch", record(load + sends + first + [("Snapshot", 0, 3)]))
        conform(20, "mismatch", record(load + sends + first[:1] + [("Snapshot", 0, 2)]))
        conform(20, "mismatch", record(load + sends + first + [("Snapshot", 0, 2), ("Restart", 0, 1)]))
        mutant = Path(tmp) / SPEC.name
        source = SPEC.read_text()
        for old, bad, invariant in [
            ("live' = Image(rows)", "live' = [i \\in 1..Len(rows) |-> Frame(rows[i].key,host)]",
             "ReplayEqualsLive"),
            ("saved \\cup {output}", "saved", "ReceiptAtomic"),
            ("Row(active,Len(output))", "Row(active,Len(output)-1)", "NoLostUpdate"),
            ("Entry(active,Len(live),host)", "Entry(active,1,host)", "MonotonicTx"),
            ("\\/ Usable(k,ok) /\\ live' = Restored(k,ok)", "\\/ live' = Restored(k,ok)", "ReplayEqualsLive"),
        ]:
            assert source.count(old) == 1
            mutant.write_text(source.replace(old, bad))
            check(12, "invariant", "-json", "-config", M7, mutant, name=invariant)


if __name__ == "__main__":
    main()
