"""M12 diffLimit step (docs/contracts/m12.md §5): with diffLimit, apply, revertTo and importCsv add exact
counts, cut changes and diff at the limit and say truncated; without it they answer as in M11; the
cut never changes what is committed or what changesSince returns; a retry must resend the same
diffLimit. Each write runs on two workbooks with the same history, one with and one without the
limit, and the limited value must be the unlimited one cut by the rule."""

import random
import sys
import tempfile
from pathlib import Path

from harness import SEED, Book, Failures, L, b, build, csv_bytes, serving, short


def expected(full, limit):
    """The value an unlimited write answered, cut by m12 §5 at diffLimit."""
    diff, changes = full["diff"], full["changes"]
    if changes.get("truncated"):
        cells = None
    else:
        cells = len(changes["cells"])
    counts = {"inputs": len(diff["changed_inputs"]), "recomputed": len(diff["recomputed_dependents"]), "cells": cells}
    value = dict(full)
    value["counts"] = counts
    cut = False
    if cells is not None and cells > limit:
        value["changes"] = {**{k: v for k, v in changes.items() if k != "cells"}, "cells": None, "truncated": True}
        cut = True
    elif changes.get("truncated"):
        cut = True
    if counts["inputs"] + counts["recomputed"] > limit:
        value["diff"] = None
        cut = True
    if cut:
        value["truncated"] = True
    return value


def compare(failures, label, got, full, limit):
    if not (got.ok and full.ok):
        failures.append(f"{label}: {got.describe()} / unlimited {full.describe()}")
        return
    want = expected(full.value, limit)
    value = dict(got.value)
    counts = value.get("counts") or {}
    if want["counts"]["cells"] is None:
        failures.check(f"{label}: counts.cells above maxChangeCells", isinstance(counts.get("cells"), int)
                       and counts["cells"] > L["maxChangeCells"], short(counts))
        want["counts"]["cells"] = counts.get("cells")
    failures.expect(label, value, want)


def ops(rng, n):
    edits = []
    for _ in range(n):
        r, c = rng.randint(1, 60), rng.choice("ABCD")
        edits.append({"ref": f"{c}{r}", "input": rng.choice([str(rng.randint(1, 99)), f"=A{r}*2", f"=SUM(A1:A{r})", ""])})
    return edits


def main():
    failures = Failures()
    build()
    rng = random.Random(SEED + 12)
    with tempfile.TemporaryDirectory() as tmp:
        with serving(Path(tmp) / "run", state=Path(tmp) / "state") as (bridge, server), failures.guard("diffLimit"):
            limited, full = Book(bridge), Book(bridge)
            if True:
                base = [{"ref": f"A{r}", "input": str(r)} for r in range(1, 201)] + \
                       [{"ref": f"B{r}", "input": f"=SUM($A$1:A{r})"} for r in range(1, 201)]
                for book in (limited, full):
                    book.apply(base)
                plain = limited.apply([{"ref": "C1", "input": "1"}])
                twin = full.apply([{"ref": "C1", "input": "1"}])
                failures.expect("without diffLimit the value is M11's", plain.value, twin.value)
                failures.check("without diffLimit there is no counts key", "counts" not in (plain.value or {}))
                cases = [(0, [{"ref": "C2", "input": "5"}]), (1, [{"ref": "A1", "input": "7"}]),
                         (199, [{"ref": "A2", "input": "8"}]), (200, [{"ref": "A2", "input": "9"}]),
                         (201, [{"ref": "A2", "input": "10"}]), (10000, [{"ref": "A3", "input": "11"}]),
                         (3, [{"op": "insertRows", "ref": "5:6"}]), (2, [{"op": "addSheet", "name": "Extra"}]),
                         (5, [{"op": "setFormat", "ref": "A1:B100", "format": "0.0"}])]
                cases += [(rng.choice([0, 1, 2, 10, 50, 400, 10000]), ops(rng, rng.randint(1, 30))) for _ in range(30)]
                for i, (limit, edits) in enumerate(cases):
                    got = limited.apply(edits, diffLimit=limit)
                    want = full.apply(edits)
                    compare(failures, f"write {i} at diffLimit {limit}", got, want, limit)
                    if got.ok:
                        since = limited.call("changesSince", {"tx": str(int(got.value["tx"]) - 1)})
                        failures.expect(f"write {i}: changesSince returns the uncut change set",
                                        (since.value or {}).get("changes"), [want.value.get("changes")] if want.ok else None)
                    if i == 3:
                        again = limited.call("apply", {"requestId": limited.key, "edits": edits, "diffLimit": limit})
                        failures.expect("a retry with the same diffLimit returns the original bytes", again.json, got.json)
                        other = limited.call("apply", {"requestId": limited.key, "edits": edits, "diffLimit": limit + 1})
                        failures.expect("a retry with another diffLimit", other.code, "RequestMismatch")
                        bare = limited.call("apply", {"requestId": limited.key, "edits": edits})
                        failures.expect("a retry without diffLimit", bare.code, "RequestMismatch")
                failures.expect("the limited and unlimited workbooks hold the same grid", limited.grid() == full.grid(), True)
                huge = [{"ref": f"E{r}", "input": f"=B{r}+{r}"} for r in range(1, 501)]
                for book in (limited, full):
                    book.apply(huge)
                for limit in (0, 499, 10000):
                    compare(failures, f"a 700-cell recalculation at diffLimit {limit}",
                            limited.apply([{"ref": "A1", "input": str(limit + 3)}], diffLimit=limit),
                            full.apply([{"ref": "A1", "input": str(limit + 3)}]), limit)
                wide = csv_bytes([[r * c for c in range(1, 40)] for r in range(1, 301)])
                got = limited.call("importCsv", {"requestId": limited.next_key(), "ref": "Extra!A1", "bytes": b(wide)})
                want = full.call("importCsv", {"requestId": full.next_key(), "ref": "Extra!A1", "bytes": b(wide)})
                failures.check("importCsv answers counts without diffLimit (default maxChangeCells)",
                               got.ok and (got.value or {}).get("counts", {}).get("cells") == 11700, got.describe())
                failures.expect("importCsv: over 10,000 cells truncated", ((got.value or {}).get("changes") or {}).get("truncated"), True)
                failures.expect("importCsv: identical on both workbooks", got.json, want.json)
                for limit in (0, 500):
                    tx = limited.call("revertTo", {"requestId": limited.next_key(), "tx": "3", "diffLimit": limit})
                    twin = full.call("revertTo", {"requestId": full.next_key(), "tx": "3"})
                    compare(failures, f"revertTo at diffLimit {limit}", tx, twin, limit)
                for bad in (-1, L["maxChangeCells"] + 1, 1.5, "10", None, True):
                    failures.expect(f"diffLimit {bad!r}", limited.apply([], diffLimit=bad).code, "InvalidRequest")
    return failures.report("diff")


if __name__ == "__main__":
    sys.exit(main())
