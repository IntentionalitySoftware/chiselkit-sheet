"""Build the M9 candidates once: the M8 native session peer and the production
WASM tiers (target/m5/wasm, the same M5 build and size path M8 measures)."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/m5/wasm"))
import build  # noqa: E402


def main():
    build.cmd("cargo", "build", "--release", "--manifest-path", ROOT / "crates/diff-harness/m8/Cargo.toml",
              "--target-dir", ROOT / "target")
    artifacts = build.BUILD / "wasm"
    artifacts.mkdir(parents=True, exist_ok=True)
    build.build_candidates(artifacts)
    print("M9 candidates built: target/release/m8-native, target/m5/wasm/tier3_xlsx.wasm")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode or 1) from None
