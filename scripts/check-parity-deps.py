"""Verify the actual engine-check dependency graph, not just manifest text."""

import json
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
harness = root / "crates/diff-harness"
core = root / "crates/engine-core"
fork = root / "crates/engine-base"
oracle = root / "oracle/ironcalc-upstream/base"
check = harness / "engine-check"
metadata = json.loads(subprocess.check_output([
    "cargo", "metadata", "--format-version", "1", "--manifest-path", check / "Cargo.toml",
]))
paths = {p["id"]: Path(p["manifest_path"]).resolve().parent for p in metadata["packages"]}
edges = {paths[n["id"]]: {paths[d] for d in n["dependencies"]} for n in metadata["resolve"]["nodes"]}


def closure(path):
    pending = [path]
    seen = set()
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(edges[node])
    return seen


if not {harness, core} <= edges[check]:
    raise SystemExit("engine-check must link both diff-harness and engine-core")
if oracle not in edges[harness] or fork in closure(harness) or core in closure(harness):
    raise SystemExit("oracle adapter must use the pinned base and not the engine")
if fork not in closure(core) or any(p.is_relative_to(root / "oracle") for p in closure(core)):
    raise SystemExit("engine-core must use the fork and have no oracle dependencies")
print("Parity dependencies OK: pinned base and fork resolve on separate paths")
