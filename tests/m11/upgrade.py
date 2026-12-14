"""M11 upgrade step (docs/contracts/m11.md §1): workbooks written by the M10 Worker, built from main
2d1c16a, open under the M11 build with the same values, formulas, tabs, names and provenance; their
receipts answer the original bytes; new writes continue at the next tx; their M10-era history is
readable at past txs and revertible, and changesSince over it answers ChangesUnavailable ("release")."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from harness import ROOT, Failures, Workerd, b, build, ctx, details, new_workbook, stage

M10_COMMIT = "2d1c16a"
CACHE = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")) / "m11-upgrade"
CSV = b"item,qty,price,total\nA,3,2.5,=B2*C2\nB,4,1.25,=B3*C3\n,,,=SUM(D2:D3)\n"


def m10_dist():
    """sheets/worker/dist as the M10 release built it (cached by commit)."""
    sha = subprocess.run(["git", "rev-parse", M10_COMMIT + "^{commit}"], capture_output=True, text=True, cwd=ROOT,
                         check=True).stdout.strip()
    dist = CACHE / "dist"
    if (CACHE / "COMMIT").exists() and (CACHE / "COMMIT").read_text() == sha and (dist / "sheets.mjs").exists():
        return dist
    source = CACHE / "src"
    if source.exists():
        subprocess.run(["git", "worktree", "remove", "--force", source], cwd=ROOT)
        shutil.rmtree(source, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=ROOT, check=True)
    subprocess.run(["git", "worktree", "add", "--detach", source, sha], cwd=ROOT, check=True)
    env = {**os.environ, "CARGO_TARGET_DIR": str(CACHE / "target")}
    worker = source / "sheets/worker"
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=worker, env=env, check=True)
    subprocess.run(["npm", "run", "build"], cwd=worker, env=env, check=True)
    shutil.rmtree(dist, ignore_errors=True)
    shutil.copytree(worker / "dist", dist)
    (CACHE / "COMMIT").write_text(sha)
    subprocess.run(["git", "worktree", "remove", "--force", source], cwd=ROOT)
    return dist


def picture(bridge, workbook, at=None):
    out = {}
    extra = {} if at is None else {"at": at}
    for method, payload in (("inspect", {}), ("read", {"ref": "A1:H90", "formulas": True}),
                            ("lastEdited", {"ref": "A1:H90"})):
        if at is not None and method == "lastEdited":
            continue
        result = bridge.call(method, ctx(workbook), {**payload, **extra})
        value = dict(result.value or {"failed": result.describe()})
        value.pop("tx", None)
        out[method] = value
    return out


def main():
    failures = Failures()
    build()
    old = m10_dist()
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        books, receipts, before = [new_workbook(), new_workbook()], {}, {}
        server = Workerd(stage(Path(tmp) / "m10", dist=old, host=None), state)
        bridge = server.start()
        try:
            failures.check("M10 create", bridge.call("create", ctx(books[0]), {}).ok)
            for i in range(1, 71):
                edits = [{"ref": f"A{i}", "input": str(i)}, {"ref": f"B{i}", "input": f"=A{i}*2"},
                         {"ref": "C1", "input": f"=SUM(B1:B{i})"}]
                result = bridge.call("apply", ctx(books[0]), {"requestId": i, "edits": edits})
                if i in (1, 64, 70):
                    receipts[i] = (edits, result.json)
            failures.check("M10 open csv", bridge.call("open", ctx(books[1]), {"format": "csv", "bytes": b(CSV)}).ok)
            bridge.call("apply", ctx(books[1]), {"requestId": 1, "edits": [{"ref": "B2", "input": "5"}]})
            for book in books:
                before[book] = picture(bridge, book)
        finally:
            server.stop()

        server = Workerd(stage(Path(tmp) / "m11", host=None), state)
        bridge = server.start()
        try:
            for i, book in enumerate(books):
                failures.expect(f"book {i}: the M11 build answers the M10 state", picture(bridge, book), before[book])
            for i, (edits, raw) in receipts.items():
                again = bridge.call("apply", ctx(books[0]), {"requestId": i, "edits": edits})
                failures.expect(f"an M10 receipt ({i}) answers its original bytes", again.json, raw)
            new = bridge.call("apply", ctx(books[0]), {"requestId": 71, "edits": [{"op": "insertRows", "ref": "1:1"}]})
            failures.check("a new structural write continues at the next tx", new.ok and new.value["tx"] == "71",
                           new.describe())
            failures.check("with previous and changes", new.ok and {"previous", "changes"} <= set(new.value))
            refused = bridge.call("changesSince", ctx(books[0]), {"tx": "0"})
            failures.expect("changesSince over M10-era history", refused.code, "ChangesUnavailable")
            failures.expect("reason release", (details(refused) or {}).get("reason") if refused.code else None,
                            "release")
            served = bridge.call("changesSince", ctx(books[0]), {"tx": "70"})
            failures.check("changesSince from the upgrade on", served.ok and served.value["changes"] == [new.value["changes"]],
                           served.describe())
            then = bridge.call("read", ctx(books[0]), {"ref": "A1:C40", "formulas": True, "at": "35"})
            failures.check("read at an M10-era tx", then.ok and then.value["values"][34][0] == ["number", "4041800000000000"]
                           and then.value["values"][35][0] == ["blank"], then.describe())
            reverted = bridge.call("revertTo", ctx(books[0]), {"requestId": 72, "tx": "70"})
            failures.check("revertTo an M10-era tx", reverted.ok, reverted.describe())
            failures.expect("which restores the M10 state", picture(bridge, books[0])["read"], before[books[0]]["read"])
        finally:
            server.stop()
    return failures.report("upgrade")


if __name__ == "__main__":
    sys.exit(main())
