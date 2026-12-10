"""Check clean, seeded, longer versions of the locked ledgers with the release p99 gate."""

import argparse
import hashlib
from importlib import import_module
import random
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

import gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    sys.path.insert(0, str(gate.ROOT / "scripts"))
    models = import_module("generate-m3-fixtures")
    oracle = gate.build("release", "oracle")
    queue = []
    with TemporaryDirectory() as temp:
        for spec in models.MODELS:
            count = rng.randint(1600, 2400)
            f = models.fixture(spec, models.FIRST + count - 1, args.seed)
            s = gate.clean_scenario(f)
            snap, = gate.run(oracle, s)
            assert not any(cell[4][0] == "error" for cell in snap["cells"]), spec.slug
            flags, = gate.expected_flags(s, [snap])
            assert flags == [], (spec.slug, flags)
            targets = gate.sampled_targets(f, snap, rng, False)
            s["steps"][0]["targets"] = targets
            stamps = {tuple(addr): 1 for *addr, _ in f["cells"]}
            referee = gate.Referee(s, snap)
            digests = [hashlib.sha256(gate.wire(gate.proof(referee, a, stamps)).encode()).hexdigest()
                       for a in targets]
            path = Path(temp, spec.slug)
            path.mkdir()
            (path / "input.json").write_text(gate.wire(s))
            (path / "expected.json").write_text(gate.wire([{"flags": "[]", "proofs": digests}]))
            print(f"{spec.slug}: seed={args.seed} ledger_rows={count} cells={len(f['cells'])}", flush=True)
            queue.append((spec.slug, path, True))
        errors = []
        candidate = gate.build("release", "candidate")
        for item in queue:
            try:
                gate.check_candidate("release", [item], candidate)
            except AssertionError as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("larger seeded model failures", errors)


if __name__ == "__main__":
    main()
