"""Non-gate: time the same target twice, immediately after each real edit."""

import argparse
from importlib import import_module
import json
import random
from statistics import median
import sys

from gate import FIXTURES, ROOT, build, clean_scenario, run


def fixtures(large_seed):
    if large_seed is None:
        for path in sorted(FIXTURES.glob("*.json")):
            yield path.stem, json.loads(path.read_bytes())
        return
    rng = random.Random(large_seed)
    sys.path.insert(0, str(ROOT / "scripts"))
    models = import_module("generate-m3-fixtures")
    for spec in models.MODELS:
        n = rng.randint(1600, 2400)
        yield spec.slug, models.fixture(spec, models.FIRST + n - 1, large_seed)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--edits", type=int, default=11)
    p.add_argument("--large-seed", type=int, help="generate longer seeded ledgers instead")
    args = p.parse_args()
    if args.edits < 1:
        p.error("expected at least one edit")
    exe = build("release", "candidate")
    for name, fixture in fixtures(args.large_seed):
        scenario = clean_scenario(fixture)
        target = fixture["targets"][0]
        query = [target, target]
        scenario["steps"][0]["targets"] = query
        sheet, row, col = 1, 8000, 5
        assert all(tuple(cell[:3]) != (sheet, row, col) for cell in fixture["cells"])
        scenario["steps"].extend(dict(cells=[[sheet, row, col, str(i + 1)]], targets=query)
                                 for i in range(args.edits))
        initial, *edits = run(exe, scenario, "fixture")
        for result in [initial, *edits]:
            first, second = result["proofs"]
            assert isinstance(first, str) and len(first) == 64 and first == second
        cold, warm = zip(*(result["ns"] for result in edits))
        extra = [a - b for a, b in zip(cold, warm)]
        print(f"{name}: cells={len(fixture['cells'])} n={len(extra)} initial={initial['ns'][0]/1e6:.3f} "
              f"cold={median(cold)/1e6:.3f} warm={median(warm)/1e6:.6f} "
              f"paired_extra={median(extra)/1e6:.3f} max_extra={max(extra)/1e6:.3f} ms",
              flush=True)


if __name__ == "__main__":
    main()
