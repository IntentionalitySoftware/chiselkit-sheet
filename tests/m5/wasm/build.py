"""Measure the actual optimized wasm (including executable recursive frames)."""

import hashlib
import math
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
OPT_LEVEL = "2"
CEILINGS = (292_000, 355_000, 407_000, 591_000, 1_100_000)
CORE_FRAMES = ("evaluate_node_or_union", "evaluate_node_in_context", "evaluate_cell")
DISPATCH = ("evaluate_function", "tier_dispatch")
PROLOGUE = re.compile(r"\(global\.set \$__stack_pointer\s+(?:\(local\.tee \$\S+\s+)?"
                      r"\(i32\.(?:sub|add)\s+\(global\.get \$__stack_pointer\)\s+\(i32\.const (-?\d+)\)")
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


def method(name):
    """The engine `Model` method a mangled function name belongs to, if any."""
    m = re.search(r"(?:ironcalc_base|engine_base)\S*Model(\d+)(\w+)$", name)
    return m[2] if m and len(m[2]) == int(m[1]) else None


def shadow(name, body):
    """Bytes of shadow stack a function holds while it runs: 0 if it never moves the stack pointer."""
    dec = PROLOGUE.search(body)
    if dec:
        size = int(dec[1]) if "i32.sub" in dec[0] else -int(dec[1])
        assert size > 0, f"shadow stack grows upward in {name}"
        return size
    assert "(global.set $__stack_pointer" not in body, f"nonstandard shadow-stack use in {name}"
    return 0


def frames(wat):
    """Shadow-stack bytes of the recursive frames, of the dispatch, and of the dispatch path: the most
    the dispatch and the functions it calls hold on the shadow stack before the recursion re-enters a
    recursive frame (direct calls; a cycle outside the recursive frames is cut where it closes)."""
    starts, bodies = {}, {}
    for m in re.finditer(r"^ \(func \$(\S+) ", wat, re.M):
        starts.setdefault(m[1], []).append(m.start())
    for name, at in starts.items():
        bodies[name] = wat[at[0]:wat.index("\n )", at[0])]
    core = {n for n in bodies if method(n) in CORE_FRAMES}
    held, done = {}, {}

    def path(name, open_):
        if name in core:
            return 0
        if name in done:
            return done[name]
        if name not in bodies or name in open_:
            return None
        open_.add(name)
        if name not in held:
            held[name] = shadow(name, bodies[name])
        deeper = [d for c in dict.fromkeys(re.findall(r"\(call \$([^\s()]+)", bodies[name]))
                  if (d := path(c, open_)) is not None]
        open_.discard(name)
        done[name] = held[name] + max(deeper) if deeper else None
        return done[name]

    result = {}
    for symbol in (*CORE_FRAMES, *DISPATCH):
        hits = [n for n, at in starts.items() if method(n) == symbol for _ in at]
        if not hits:
            continue
        assert len(hits) == 1, f"ambiguous frame for Model::{symbol}"
        text = bodies[hits[0]]
        if symbol in CORE_FRAMES:
            assert PROLOGUE.search(text), f"missing shadow-stack prologue for Model::{symbol}"
        result[symbol] = shadow(f"Model::{symbol}", text)
        if symbol in DISPATCH:
            reach = path(hits[0], set())
            assert reach is not None, f"Model::{symbol} never re-enters the recursion"
            result[f"{symbol}_path"] = reach
    assert all(result.get(f, 0) > 0 for f in CORE_FRAMES), f"missing recursive frames: {result}"
    return result


def recursion_guard():
    """engine-base's recursion limits: (formulas deep, bytes of stack), from its own source."""
    text = (ROOT / "crates/engine-base/src/evaluation.rs").read_text()
    limits = []
    for name in ("DEFAULT_MAX_DEPTH", "DEFAULT_MAX_STACK"):
        m = re.search(rf"^const {name}: usize = ([\d_]+(?: \* [\d_]+)*);$", text, re.M)
        assert m, f"recursion guard {name} not found in engine-base"
        limits.append(math.prod(int(f.replace("_", "")) for f in m[1].split(" * ")))
    return tuple(limits)


def dispatch(name, row):
    key = "tier_dispatch" if "tier_dispatch" in row else "evaluate_function"
    assert key in row and f"{key}_path" in row, f"{name}: missing dispatch: {row}"
    return row[key], row[f"{key}_path"]


def check_frames(rows, guard=None):
    """Recursive frames equal in every tier; a lower tier's dispatch path holds at most full's plus its
    own dispatch frame; and in every tier the recursion guard's depth binds before its stack bound."""
    depth, stack = guard or recursion_guard()
    full = rows["tier3_full"]
    assert "evaluate_function" in full, f"missing full dispatch: {full}"
    _, limit = dispatch("tier3_full", full)
    for name, row in rows.items():
        for key in CORE_FRAMES:
            assert row[key] == full[key], f"{name} {key} = {row[key]}, full = {full[key]}"
        own, path = dispatch(name, row)
        assert path <= limit + own, f"{name} dispatch path {path} B > full {limit} B + {own} B: {row} vs {full}"
        level = sum(row[key] for key in CORE_FRAMES) + path
        assert depth * level <= stack, (
            f"{name}: {depth} nested formulas of {level} B pass the {stack} B recursion guard")


def check_ungated(full, reference):
    assert full == reference, f"tier3 frames {full}, independently ungated {reference}"


def frame_controls(rows):
    """Each changed or grown frame must fail the frame rules (docs/contracts/m5.md)."""
    full, lower = rows["tier3_full"], rows["tier0_calc"]
    key = "tier_dispatch" if "tier_dispatch" in lower else "evaluate_function"
    own, _ = dispatch("tier0_calc", lower)
    level = max(sum(r[k] for k in CORE_FRAMES) + dispatch(n, r)[1] for n, r in rows.items())
    depth, _ = recursion_guard()
    controls = {
        "a lower-tier recursive frame grows": ({"tier0_calc": {**lower, "evaluate_cell": lower["evaluate_cell"] + 16}}, None),
        "a lower-tier dispatch path outgrows full's": (
            {"tier0_calc": {**lower, f"{key}_path": full["evaluate_function_path"] + own + 16}}, None),
        "full dispatch is missing": (
            {"tier3_full": {k: v for k, v in full.items() if not k.startswith("evaluate_function")}}, None),
        "the recursion outgrows the stack guard": ({}, (depth, depth * level - 1)),
    }
    for name, (change, guard) in controls.items():
        try:
            check_frames({**rows, **change}, guard)
        except AssertionError:
            continue
        raise AssertionError(f"frame control passed: {name}")
    for k in full:
        try:
            check_ungated({**full, k: full[k] + 16}, full)
        except AssertionError:
            continue
        raise AssertionError(f"frame control passed: {k} differs from the ungated build")
    print(f"frame controls rejected: {', '.join(controls)}, and each of {', '.join(full)} "
          "differing from the ungated build", flush=True)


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
        check_ungated(full, reference)
        print(f"tier3_full = ungated control: {reference}")


def build_candidates(artifacts):
    if not (ROOT / "crates/engine-wasm/Cargo.toml").is_file():
        raise SystemExit("candidate missing: crates/engine-wasm/Cargo.toml")
    target = BUILD / "candidate-build"
    env = dict(os.environ, CARGO_PROFILE_RELEASE_LTO="true", CARGO_PROFILE_RELEASE_PANIC="abort",
               CARGO_PROFILE_RELEASE_CODEGEN_UNITS="1", CARGO_PROFILE_RELEASE_OPT_LEVEL=OPT_LEVEL,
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
    frame_controls(rows)
    ungated_control(env, rows["tier3_full"])
