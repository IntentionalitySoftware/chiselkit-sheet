"""M5-EVAL-1: exact acyclic parity against pristine on the same host and profile."""

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "wasm"))
from build import BUILD, FEATURES, OPT_LEVEL, ROOT, TARGET, cmd, oracle
from books import books


def native(scratch, cases, opt, profile, oracle_only):
    referee = ROOT / "target/m5-referee"
    cmd("cargo", "build", "--quiet", "--locked", *opt, "--target-dir", referee,
        "--manifest-path", ROOT / "crates/diff-harness/m5/referee/Cargo.toml")
    journal = "".join(json.dumps(row["request"]) + "\n" for row in cases)

    def capture(file, *args):
        with file.open("w") as out:
            cmd(*args, input=journal, text=True, stdout=out)
        return file

    ref = capture(scratch / "native-ref.jsonl", referee / profile / "m5-referee", "oracle")
    outputs = []
    if not oracle_only:
        target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
        cmd("cargo", "build", "--quiet", *opt, "--target-dir", target,
            "--manifest-path", HERE.parent / "cycles/native/Cargo.toml",
            "--no-default-features", "--features", "engine-core/tier3_full")
        outputs.append(capture(scratch / "native-fork.jsonl", target / profile / "m5-cycle-native"))
    print(f"M5-EVAL-1 {profile}/native:", flush=True)
    cmd("node", HERE / "host.mjs", "native", scratch / "cases.json", ref, *outputs)


def candidate(profile, opt):
    target = BUILD / "candidate-build"
    env = dict(os.environ, CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_RELEASE_LTO="true",
               CARGO_PROFILE_RELEASE_PANIC="abort", CARGO_PROFILE_RELEASE_CODEGEN_UNITS="1",
               CARGO_PROFILE_RELEASE_OPT_LEVEL=OPT_LEVEL, CARGO_PROFILE_RELEASE_DEBUG="0",
               CARGO_PROFILE_RELEASE_STRIP="none",
               RUSTFLAGS='--cfg getrandom_backend="unsupported" -Csymbol-mangling-version=v0')
    cmd("cargo", "build", "--quiet", *opt, "--target-dir", target, "--target", TARGET,
        "-p", "engine-wasm", "--no-default-features", "--features", "tier3_full", env=env)
    module = target / TARGET / profile / "engine_wasm.wasm"
    if profile == "release":
        optimized = BUILD / "acyclic-tier3-full.wasm"
        cmd("wasm-opt", "-Oz", "--strip-debug", *FEATURES, module, "-o", optimized)
        module = optimized
    return module


def workerd(scratch, glue, module):
    # Embed the actual wasm-bindgen shim *and* its pristine inline JS imports.
    files = [("worker.mjs", "esModule", HERE / "worker.mjs"),
             ("check.mjs", "esModule", HERE / "check.mjs"),
             ("runner.mjs", "esModule", HERE.parent / "wasm/runner.mjs"),
             ("cases", "json", scratch / "cases.json"),
             (glue.name, "esModule", glue),
             ("upstream.wasm", "wasm", glue.with_name("m5_upstream_wasm_bg.wasm"))]
    for src in sorted((glue.parent / "snippets").rglob("*.js")):
        files.append((src.relative_to(glue.parent).as_posix(), "esModule", src))
    if module:
        files.append(("candidate", "wasm", module))
    else:
        none = scratch / "null.json"
        none.write_text("null")
        files.append(("candidate", "json", none))
    entries = []
    for name, kind, src in files:
        dest = scratch / name
        if dest != src:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        entries.append(f'(name = "{name}", {kind} = embed "{name}")')
    config = scratch / "config.capnp"
    config.write_text('using Workerd = import "/workerd/workerd.capnp";\n'
                      'const config :Workerd.Config = (services = [(name = "acyclic", worker = ('
                      'compatibilityDate = "2026-11-01", modules = ['
                      + ",\n".join(entries) + "]))]);\n")
    cmd("workerd", "test", config)


def main():
    if not __debug__:
        raise SystemExit("run without Python optimization")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=int(os.environ.get("M5_SEED", "105")))
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    cmd("node", HERE / "test-check.mjs")
    cases = books(args.seed)
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        (scratch / "cases.json").write_text(json.dumps(cases))
        for profile, opt in (("debug", []), ("release", ["--release"])):
            glue = oracle(profile)
            native(scratch, cases, opt, profile, args.oracle_only)
            module = None if args.oracle_only else candidate(profile, opt)
            for host in ("node", "bun"):
                print(f"M5-EVAL-1 {profile}/{host}:", flush=True)
                cmd(host, HERE / "host.mjs", "wasm", scratch / "cases.json", glue,
                    *([module] if module else []))
            print(f"M5-EVAL-1 {profile}/workerd:", flush=True)
            workerd(scratch, glue, module)


if __name__ == "__main__":
    main()
