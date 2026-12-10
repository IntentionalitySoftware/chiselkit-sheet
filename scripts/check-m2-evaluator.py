#!/usr/bin/env python3
"""Compare the fork's evaluator sources directly with the SHA-locked oracle."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "oracle/ironcalc-upstream/base/src"
FORK = ROOT / "crates/engine-base/src"
RANDOM = Path("functions/math_and_trigonometry/random.rs")


def allowed(path, upstream, candidate):
    if candidate == upstream:
        return True
    if path == Path("lib.rs"):
        return candidate.rstrip() == upstream.rstrip() + b"\n\npub mod host_entropy;"
    if path == RANDOM:
        imports, _, _ = upstream.partition(b"#[cfg(")
        _, start, methods = upstream.partition(b"impl<'a> Model<'a> {")
        leaf = b"fn random() -> f64 {\n    crate::host_entropy::draw()\n}\n\n"
        return candidate in (imports + leaf + start + methods,
                             imports + b"#[inline(never)]\n" + leaf + start + methods)
    return False


def sources(root):
    return {p.relative_to(root) for p in root.rglob("*.rs")
            if "test" not in p.relative_to(root).parts}


def main():
    upstream, fork = sources(UPSTREAM), sources(FORK)
    bad = sorted((fork - upstream - {Path("host_entropy.rs")}) | (upstream - fork)
                 | {p for p in upstream & fork
                    if not allowed(p, (UPSTREAM / p).read_bytes(), (FORK / p).read_bytes())})
    if bad:
        print("M2 FAIL evaluator sources: restore these upstream files or remove extra hooks:")
        for path in bad:
            print(f"  crates/engine-base/src/{path}")
        return 1
    print("M2 evaluator sources OK (only the entropy provider may differ)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
