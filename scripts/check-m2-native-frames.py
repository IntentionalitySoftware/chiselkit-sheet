#!/usr/bin/env python3
"""Compare linked M2 ELF frames. Requires GNU target binutils/linkers and rustup llvm-tools.

LLVM emits .stack_sizes after frame layout; it counts local storage, spills and
saved registers, not a caller's return address. Release keeps line tables to
identify an inlined evaluate_formula_cell without disabling optimization.
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "crates/diff-harness/m2"
TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")
FUNCTIONS = ("run_top", "evaluate_formula_cell", "evaluate_cell",
             "evaluate_node_in_context", "evaluate_node_or_union")
MODEL = "<ironcalc_base::model::Model>::"


def output(*args, stdin=None):
    return subprocess.run(args, input=stdin, text=True, stdout=subprocess.PIPE,
                          check=True, cwd=ROOT).stdout


def symbols(binary, llvm):
    found = {}
    symbol = re.compile(re.escape(MODEL) + "(" + "|".join(FUNCTIONS) + r")(?: \(\.llvm\.\d+\))?")
    for line in output(llvm / "llvm-nm", "--demangle", "--print-size", binary).splitlines():
        fields = line.split(maxsplit=3)
        if len(fields) != 4 or not (match := symbol.fullmatch(fields[3])):
            continue
        address, size, kind, literal = fields
        name = match[1]
        if name in found or kind not in ("t", "T") or not int(size, 16):
            raise ValueError(f"{binary}: ambiguous/non-code symbol {name}: {line}")
        found[name] = (literal, int(address, 16), int(size, 16))
    return found


def require_inline_site(binary, target, start, size):
    addresses = "".join(f"{pc:x}\n" for pc in range(start, start + size,
                                                     4 if target.startswith("aarch64") else 1))
    tool = target.replace("-unknown", "") + "-addr2line"
    info = output(tool, "--exe", binary, "--functions", "--demangle", "--inlines",
                  stdin=addresses)
    if not re.search(r"^(?:[^\n]*::)?evaluate_formula_cell\n[^\n]*/evaluation\.rs:\d+", info, re.M):
        raise ValueError(f"{binary}: no evaluate_formula_cell inline site in Model::evaluate_cell")


def measure(binary, llvm, target, profile):
    code = symbols(binary, llvm)
    records = output(llvm / "llvm-readobj", "--demangle", "--stack-sizes", binary)
    if f"\nArch: {target.split('-')[0]}\n" not in records:
        raise ValueError(f"{binary}: wrong ELF architecture for {target}")
    sizes = {}
    for name in FUNCTIONS:
        if name == "evaluate_formula_cell" and profile == "release" and name not in code:
            continue
        if name not in code:
            raise ValueError(f"{binary}: missing Model::{name}")
        matches = re.findall(r"^    Functions: \[" + re.escape(code[name][0])
                             + r"\]\n    Size: (0x[0-9a-fA-F]+)$", records, re.M)
        if len(matches) != 1 or not int(matches[0], 16):
            raise ValueError(f"{binary}: expected one nonzero LLVM stack size for {name}, got {matches}")
        sizes[name] = int(matches[0], 16)
    if "evaluate_formula_cell" not in sizes:
        require_inline_site(binary, target, *code["evaluate_cell"][1:])
        sizes["evaluate_cell (includes inlined evaluate_formula_cell)"] = sizes.pop("evaluate_cell")
    return sizes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("debug", "release"))
    args = parser.parse_args()
    profiles = [args.profile] if args.profile else ["debug", "release"]
    host = re.search(r"^host: (.+)$", output("rustc", "-vV"), re.M).group(1)
    llvm = Path(output("rustc", "--print", "sysroot").strip()) / "lib/rustlib" / host / "bin"
    out = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve() / "m2-native-frames"
    env = {**os.environ, "LC_ALL": "C", "RUSTC_BOOTSTRAP": "1",
           "CARGO_ENCODED_RUSTFLAGS": "-Zemit-stack-sizes",
           "CARGO_PROFILE_RELEASE_DEBUG": "line-tables-only"}
    failed = False
    for target in TARGETS:
        if target != host:
            env.setdefault(f"CARGO_TARGET_{target.replace('-', '_').upper()}_LINKER",
                           target.replace("-unknown", "") + "-gcc")
        for profile in profiles:
            pair = []
            for name in ("oracle", "candidate"):
                subprocess.run(["cargo", "build", "--quiet", "--manifest-path", SUITE / name / "Cargo.toml",
                                "--target", target, "--target-dir", out, "--profile",
                                "dev" if profile == "debug" else "release"], cwd=ROOT, env=env, check=True)
                pair.append(measure(out / target / profile / f"m2-{name}", llvm, target, profile))
            oracle, candidate = pair
            for name in sorted(oracle.keys() | candidate.keys()):
                a, b = oracle.get(name), candidate.get(name)
                print(f"{target} {profile} {name}: pristine={a} zero-tier={b}"
                      + ("" if a == b else " FAIL"), flush=True)
            failed |= oracle != candidate
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"M2 native frame check failed: {exc}")
