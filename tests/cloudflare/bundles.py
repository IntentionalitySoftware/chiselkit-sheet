"""Generate the staging bundles: DCF and freight (M6 scenario, seed 73) and a synthetic
'big' book whose load delta exceeds Cloudflare's 2 MB SQLite value limit.

usage: python3 tests/cloudflare/bundles.py OUT_DIR
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/m6")]
from run import generate
from scenario import prepare
import volatile


def big_book(cells=14_000, width=150):
    filler = [[1, 20 + i // 20, 10 + i % 20, f"row{i:06d}-" + "x" * width] for i in range(cells)]
    return {**volatile.BOOK, "cells": volatile.BOOK["cells"] + filler}


def main():
    out = Path(sys.argv[1]).resolve()
    os.chdir(ROOT)
    for case in prepare(73, False):
        d = out / case["id"]
        d.mkdir(parents=True, exist_ok=True)
        generate(d, case["book"], case["spec"])
        (d / "case.json").write_text(json.dumps(case))
    d = out / "big"
    d.mkdir(parents=True, exist_ok=True)
    generate(d, big_book(), volatile.spec(), budget=100_000_000)
    for name in ("dcf", "freight-tariff", "big"):
        print(name, (out / name / "bundle.json").stat().st_size, "bytes")


if __name__ == "__main__":
    main()
