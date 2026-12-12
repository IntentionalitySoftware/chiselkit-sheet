"""M8 is a consumer: compile and exercise only the public session API."""

import hashlib
import subprocess
import tempfile
from pathlib import Path

import cases
import controls
from hosts import NATIVE, Peer, workerd_tools
from reference import HERE, ROOT, build, pristine


def exercise(kind, answers, module=None):
    with tempfile.TemporaryDirectory() as directory, Peer(kind, Path(directory)/kind, module) as peer:
        cases.revenue(peer, answers["revenue"])
        print(f"M8 {kind}: v1 + v2, replacement, cold replay and independent XLSX OK")
        cases.replay(peer)
        cases.refusals(peer)
        cases.limits(peer)
        print(f"M8 {kind}: SQLite, failed append, restart, replay refusal, bounds and handles OK")
        cases.precedence(peer)
        print(f"M8 {kind}: precedence and independent recalculation OK")
        cases.lookups(peer, answers["lookups"])


def main():
    if not __debug__:
        raise SystemExit("M8 requires Python assertions")
    workerd_tools()
    print("==> M8 independent native and WASM reference answers")
    answers = pristine()
    controls.run(answers)
    print("==> M8 controls passed; starting candidate: native release public API")
    manifest = ROOT / "crates/diff-harness/m8/Cargo.toml"
    build.cmd("cargo", "build", "--release", "--manifest-path", manifest, "--target-dir", ROOT / "target")
    exercise("native", answers["native"])
    build.cmd(NATIVE, "work")

    print("==> M8 production WASM, M5 tier exclusions, frames, sizes and imports")
    artifacts = build.BUILD / "wasm"
    artifacts.mkdir(parents=True, exist_ok=True)
    build.build_candidates(artifacts)
    build.cmd("node", HERE / "exports.mjs", *(artifacts / f"{tier}.wasm" for tier in build.TIERS))
    for package in ("engine-facade-wasm", "engine-facade-cli"):
        tree = build.output("cargo", "tree", "-p", package, "-e", "normal", "--prefix", "none")
        assert not any(line.startswith("engine-wasm ") for line in tree.splitlines()), package
    module = artifacts / "tier3_xlsx.wasm"
    identity = hashlib.sha256(module.read_bytes()).hexdigest()
    print(f"M8 ABI 1 / replay 1: {module.name} SHA256 {identity}")
    for kind in ("node", "workerd"):
        assert hashlib.sha256(module.read_bytes()).hexdigest() == identity
        exercise(kind, answers["wasm"], module)
    print("M8 gate OK")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode or 1) from None
