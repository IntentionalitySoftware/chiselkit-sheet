"""Mandatory red-team regressions, independent of M2_CASES and M2_SEED."""

import hashlib
import json

from redteam.cycle_histories import generated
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


def scenarios():
    a, b, c, d = [(1, 1, j) for j in range(1, 5)]
    circ = ["error", "#CIRC!"]
    yield dict(name="cold-cycle-entry-from-earlier-dependent", cells=[a, b, c, d], batches=[
        batch([put(a, "=D1"), put(b, "=D1"), put(c, "=ISERROR(B1)"), put(d, "=B1+C1")],
              (a, circ), (b, circ), (c, ["boolean", True]), (d, circ), cone=4, cycle=True),
    ])

    cases = [generated(seed, index) for seed, indices in ROUND2.items() for index in indices]
    inputs = [dict(name=c["name"], cells=c["cells"], batches=[
        {k: b[k] for k in ("clock_ms", "seed", "ops")} for b in c["batches"]]) for c in cases]
    encoded = json.dumps(inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(encoded).hexdigest() != "79279327f35a0b821631b896e897e8409e75bed036e44537888d254f1f3e2c1d":
        raise AssertionError("CHIS-9 regression inputs differ from the original histories at ba97899")
    yield from cases
