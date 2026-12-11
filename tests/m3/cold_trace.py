"""Non-gate: time the same target twice, immediately after each real edit."""

import argparse
import json
from statistics import median

from gate import FIXTURES, build, clean_scenario, run


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--edits", type=int, default=11)
    args = p.parse_args()
    if args.edits < 1:
        p.error("expected at least one edit")
    exe = build("release", "candidate")
    for path in sorted(FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_bytes())
        scenario = clean_scenario(fixture)
        target = fixture["targets"][0]
        query = [target, target]
        scenario["steps"][0]["targets"] = query
        sheet, row, col = 1, 8000, 5
        assert all(cell[:3] != [sheet, row, col] for cell in fixture["cells"])
        scenario["steps"].extend(dict(cells=[[sheet, row, col, str(i + 1)]], targets=query)
                                 for i in range(args.edits))
        initial, *edits = run(exe, scenario, "fixture")
        for result in [initial, *edits]:
            assert result["proofs"][0] == result["proofs"][1]
        cold, warm = zip(*(result["ns"] for result in edits))
        extra = [a - b for a, b in zip(cold, warm)]
        print(f"{path.stem}: n={len(extra)} initial={initial['ns'][0]/1e6:.3f} "
              f"cold={median(cold)/1e6:.3f} warm={median(warm)/1e6:.6f} "
              f"paired_extra={median(extra)/1e6:.3f} max_extra={max(extra)/1e6:.3f} ms",
              flush=True)


if __name__ == "__main__":
    main()
