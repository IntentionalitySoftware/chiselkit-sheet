"""Measure the actual optimized wasm (including executable recursive frames)."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "target/m5"
TARGET = "wasm32-unknown-unknown"
TIERS = ("tier0_calc", "tier1_table", "tier2_finance", "tier3_full", "tier3_xlsx")
CEILINGS = (248_000, 291_000, 327_000, 497_000, 800_000)
CORE_FRAMES = ("evaluate_node_or_union", "evaluate_node_in_context", "evaluate_cell")
FEATURES = ["--enable-" + s for s in (
    "bulk-memory", "sign-ext", "nontrapping-float-to-int", "mutable-globals",
    "reference-types", "multivalue")]


def cmd(*args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def output(*args, **kwargs):
    return cmd(*args, stdout=subprocess.PIPE, text=True, **kwargs).stdout


def oracle(profile="release"):
    assert profile in ("debug", "release")
    cmd("bash", "scripts/check-oracle-types.sh", "oracle")
    expected = {}
    for line in (ROOT / "scripts/oracle.sha256").read_text().splitlines():
        digest, path = line.split("  ", 1)
        expected[path] = digest
    actual = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (ROOT / "oracle").rglob("*") if p.is_file()}
    assert actual == expected, "pristine upstream manifest mismatch"
    target = BUILD / "oracle-build"
    cmd("cargo", "build", "--quiet", "--locked", *(["--release"] if profile == "release" else []),
        "--target", TARGET, "--manifest-path", HERE / "oracle/Cargo.toml", "--target-dir", target,
        env={**os.environ, "CARGO_PROFILE_DEV_DEBUG": "0"} if profile == "debug" else None)
    assert output("wasm-bindgen", "--version").strip() == "wasm-bindgen 0.2.129"
    glue = BUILD / ("oracle-js" if profile == "release" else "oracle-debug-js")
    cmd("wasm-bindgen", "--target", "web", "--out-dir", glue,
        target / TARGET / profile / "m5_upstream_wasm.wasm")
    (glue / "package.json").write_text('{"type":"module"}\n')
    return glue / "m5_upstream_wasm.js"


def frames(wat):
    result = {}
    for symbol in (*CORE_FRAMES, "evaluate_function", "tier_dispatch"):
        pattern = rf"^ \(func \$\S*(?:ironcalc_base|engine_base)\S*Model{len(symbol)}{symbol} "
        hits = list(re.finditer(pattern, wat, re.M))
        if not hits:
            continue
        assert len(hits) == 1, f"ambiguous frame for Model::{symbol}"
        start = hits[0].start()
        end = wat.index("\n )", start)
        body = wat[start:end]
        dec = re.search(r"\(global\.set \$__stack_pointer\s+(?:\(local\.tee \$\S+\s+)?"
                        r"\(i32\.sub\s+\(global\.get \$__stack_pointer\)\s+\(i32\.const (\d+)\)",
                        body)
        assert dec, f"missing shadow-stack prologue for Model::{symbol}"
        result[symbol] = int(dec[1])
    assert all(result.get(f, 0) > 0 for f in CORE_FRAMES), f"missing recursive frames: {result}"
    return result


def check_frames(rows):
    full = rows["tier3_full"]
    assert full.get("evaluate_function", 0) > 0, f"missing full dispatch: {full}"
    for name, row in rows.items():
        for key in CORE_FRAMES:
            assert row[key] == full[key], f"{name} {key} = {row[key]}, full = {full[key]}"
        dispatch = row.get("tier_dispatch", row.get("evaluate_function", 0))
        assert 0 < dispatch <= full["evaluate_function"], f"{name} dispatch: {row} vs {full}"


def ungated_control(env, full):
    with tempfile.TemporaryDirectory(prefix="m5-ungated-") as tmp:
        source = Path(tmp) / "checkout"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(
            ".git", "target", "__pycache__", "node_modules"))
        pristine = source / "oracle/ironcalc-upstream/base/src/functions/mod.rs"
        dispatched = source / "crates/engine-base/src/functions/mod.rs"
        needle = "        crate::tiers::tier_dispatch!(self, kind, args, cell);\n"
        text = dispatched.read_text()
        assert text.count(needle) == 1 and text.replace(needle, "") == pristine.read_text(), (
            "ungated control expects exactly the allowed dispatch insertion"
        )
        shutil.copyfile(pristine, dispatched)
        target = BUILD / "ungated-build"
        cmd("cargo", "build", "--manifest-path", source / "Cargo.toml", "--target-dir", target,
            "--locked", "--release", "--target", TARGET, "-p", "engine-wasm",
            "--no-default-features", "--features", "tier3_full", env=env)
        named = Path(tmp) / "ungated.named.wasm"
        cmd("wasm-opt", "-g", "-Oz", *FEATURES, target / TARGET / "release/engine_wasm.wasm",
            "-o", named)
        reference = frames(output("wasm-dis", named))
        assert full == reference, f"tier3 frames {full}, independently ungated {reference}"
        print(f"tier3_full = ungated control: {reference}")


def build_candidates(artifacts):
    if not (ROOT / "crates/engine-wasm/Cargo.toml").is_file():
        raise SystemExit("candidate missing: crates/engine-wasm/Cargo.toml")
    target = BUILD / "candidate-build"
    env = dict(os.environ, CARGO_PROFILE_RELEASE_LTO="true", CARGO_PROFILE_RELEASE_PANIC="abort",
               CARGO_PROFILE_RELEASE_CODEGEN_UNITS="1", CARGO_PROFILE_RELEASE_OPT_LEVEL="z",
               CARGO_PROFILE_RELEASE_DEBUG="0", CARGO_PROFILE_RELEASE_STRIP="none",
               RUSTFLAGS='--cfg getrandom_backend="unsupported" -Csymbol-mangling-version=v0')
    sizes, rows = [], {}
    for n, name in enumerate(TIERS):
        features = name if n < 4 else "tier3_full,xlsx_io"
        args = ["-p", "engine-wasm", "--target", TARGET, "--no-default-features", "--features", features]
        cmd("cargo", "build", "--target-dir", target, "--release", *args, env=env)
        tree = output("cargo", "tree", *args, "-e", "normal", "--prefix", "none", "--no-dedupe",
                      "-f", "{p}|{f}", env=env).splitlines()
        packages = {s.split()[0] for s in tree}
        io_crates = packages & {"zip", "quick-xml", "engine-xlsx", "ironcalc"}
        assert n == 4 or not io_crates, f"{name}: unexpected ZIP/XML packages: {io_crates}"
        core = [s.split("|")[1].split(",") for s in tree if s.startswith("engine-core ")]
        assert core and all("exact_tokens" not in f for f in core) and "tiktoken-rs" not in packages, (
            f"{name}: production wasm must not link the native exact tokenizer")
        if n == 0:
            assert "version 132 " in output("wasm-opt", "--version"), "Binaryen 132 required"
        named = artifacts / f"{name}.named.wasm"
        module = artifacts / f"{name}.wasm"
        cmd("wasm-opt", "-g", "-Oz", *FEATURES, target / TARGET / "release/engine_wasm.wasm",
            "-o", named)
        rows[name] = frames(output("wasm-dis", named))
        cmd("wasm-opt", "--strip-debug", *FEATURES, named, "-o", module)
        size = int(output("node", HERE / "measure.mjs", module, "xlsx" if n == 4 else "core"))
        print(f"{name}: raw {module.stat().st_size} B, .br {size} B <= {CEILINGS[n]} B; "
              f"imports []; frames {rows[name]}", flush=True)
        assert size <= CEILINGS[n], f"{name}: {size} exceeds .br ceiling {CEILINGS[n]}"
        sizes.append(size)
    assert all(a < b for a, b in zip(sizes, sizes[1:])), f"nonmonotonic .br: {sizes}"
    check_frames(rows)
    ungated_control(env, rows["tier3_full"])
