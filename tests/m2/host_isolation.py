"""Compare interleaved M1/M2 books to uninterrupted seeded IronCalc controls."""

import argparse
import json
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "crates/diff-harness/m2"


def run(profile, project, binary):
    flags = ["--release"] if profile == "release" else []
    return json.loads(subprocess.check_output(
        ["cargo", "run", "--quiet", *flags, "--manifest-path",
         SUITE / project / "Cargo.toml", "--bin", binary],
        env={**os.environ, "CARGO_TARGET_DIR": os.environ.get("CARGO_TARGET_DIR", str(ROOT / "target"))},
    ))


def reference(profile):
    oracle = run(profile, "seeded-oracle", "m2-host-control")
    for lane in oracle:
        ambient = lane["ambient"]
        assert len(set(row[2] for row in ambient)) == len(ambient) == 7
        assert len(set(tuple(row[:2]) for row in ambient)) == 1
        assert len(lane["batches"]) == 3
    assert oracle[0]["ambient"][0][:2] != oracle[1]["ambient"][0][:2]
    return oracle


def compare(profile, oracle):
    candidate = run(profile, "host-check", "m2-host-check")
    if candidate != oracle:
        raise AssertionError(f"{profile} host isolation:\n got {candidate}\nwant {oracle}")
    print(f"M2 {profile} host isolation OK: two concurrent lanes match uninterrupted controls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=("debug", "release"), required=True)
    profile = parser.parse_args().profile
    compare(profile, reference(profile))
