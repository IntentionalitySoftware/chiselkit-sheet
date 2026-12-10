"""Mandatory red-team regressions, independent of M2_CASES and M2_SEED."""

import hashlib
import json
from pathlib import Path

from redteam.cycle_histories import batch as cycle_batch, generated
from redteam.installed_readers import generated as lazy_walk
from redteam.transactions import batch, put


ROUND2 = {
    718913: (108, 152, 160, 212),
    718921: (14,),
    718927: (11, 151, 171, 192),
    942071: (10, 46, 84, 125, 177, 246),
    942073: (85, 172, 213),
    942079: (20, 139, 157),
    515069246004310452: (1,),
}

LAZY_SEEDS = (942073, 3136919394231621152)


def scenarios():
    with Path(__file__).with_name("m2fuzz-regressions.jsonl").open(encoding="utf-8") as rows:
        probes = [[s, r, c] for s in (1, 703) for r in range(1, 13) for c in range(1, 9)]
        for history in map(json.loads, rows):
            yield dict(history, cells=probes)

    lazy = [lazy_walk(seed) for seed in LAZY_SEEDS]
    encoded = json.dumps(lazy, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != "6b952494a1780b0a1754c6e5edfacb22c706d6f090fbd00475d4b9fe25194a15":
        raise AssertionError("CHIS-13 lazy-reader inputs differ from the original histories at b694dc7")
    yield from lazy

    for name, formulas in (
        ("three-cell-cycle", ["-" * 142 + "A2+A3", "A1", "ISERROR(A1)"]),
        ("abs-iferror-chain", [*(f"ABS(IFERROR(A{r + 1},0))" for r in range(1, 55)),
                               "A56+A57", "A55", "ISERROR(A55)"]),
    ):
        ops = [put((1, r, 1), "=" + formula) for r, formula in enumerate(formulas, 1)]
        yield dict(name=name, cells=[], batches=[cycle_batch(*ops)])

    a, b, c, d = [(1, 1, j) for j in range(1, 5)]
    circ = ["error", "#CIRC!"]
    yield dict(name="cold-cycle-entry-from-earlier-dependent", cells=[a, b, c, d], batches=[
        batch([put(a, "=D1"), put(b, "=D1"), put(c, "=ISERROR(B1)"), put(d, "=B1+C1")],
              (a, circ), (b, circ), (c, ["boolean", True]), (d, circ)),
    ])

    cases = [generated(seed, index) for seed, indices in ROUND2.items() for index in indices]
    inputs = [dict(name=c["name"], cells=c["cells"], batches=[
        {k: b[k] for k in ("clock_ms", "seed", "ops")} for b in c["batches"]]) for c in cases]
    encoded = json.dumps(inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != "79279327f35a0b821631b896e897e8409e75bed036e44537888d254f1f3e2c1d":
        raise AssertionError("CHIS-9 regression inputs differ from the original histories at ba97899")
    yield from cases
