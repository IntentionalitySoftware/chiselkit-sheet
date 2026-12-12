#!/usr/bin/env python3
"""Compare the fork's evaluator sources directly with the SHA-locked oracle."""

import difflib
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "oracle/ironcalc-upstream/base/src"
FORK = ROOT / "crates/engine-base/src"
RANDOM = Path("functions/math_and_trigonometry/random.rs")
EVALUATION = Path("evaluation.rs")
M5_EVAL_1 = ROOT / "scripts/m5-eval-1.patch"
M5_EVAL_1_SHA256 = "444b8b16f1554b7bf7cac64851de2376e2a912e3b347efa6616ad42e46c3d18c"
PATCHED_EVALUATION_SHA256 = "af5a0b7933efbacc2b34933a4ae133de983df7d88e891dbbb8fdab622ed165ed"
LOOKUP = Path("functions/lookup_and_reference/mod.rs")
STRINGIFY = Path("expressions/parser/stringify.rs")
M8_PATCHES: dict[Path, tuple[str, str]] = {
    STRINGIFY: ("54f74edb601b46d811624bec3d7ba4bcc18da86644c037feadb2af2ff832164b",
                "b8fa7d9c17d26ed8b32d6f9fe3d60370b93a6605d846328c0081108617ab3357"),
    LOOKUP: ("d4cb625745ac04cb3a5cca8ce4faf143d9e39e77f4e32817713749cb581487c4",
             "440081bed34a714bf5d24077df8cd305aee4bc836f94ce3d493947574767e40d"),
}
# M9 (docs/contracts/m9.md): reviewed hardening patches. The builder proposes
# each path with its full pristine and patched SHA-256; the gatekeeper reviews
# the diff and pins the pair here. A pin replaces any earlier rule for its path.
M9_PATCHES: dict[Path, tuple[str, str]] = {}
# New engine-base source files the builder proposes, pinned by full SHA-256.
M9_NEW_FILES: dict[Path, str] = {}
TIER_DISPATCH = b"        crate::tiers::tier_dispatch!(self, kind, args, cell);\n"
DISPATCH_POINT = b"        match kind {\n            Function::And => self.fn_and(args, cell),"
TZ_SELECTOR = b"""#[cfg(feature = "tz_db")]
mod os_tz;
#[cfg(feature = "tz_db")]
pub(crate) use os_tz::*;
#[cfg(not(feature = "tz_db"))]
mod utc_tz;
#[cfg(not(feature = "tz_db"))]
pub(crate) use utc_tz::*;
"""


def patch_pin(upstream, candidate):
    return hashlib.sha256(upstream).hexdigest(), hashlib.sha256(candidate).hexdigest()


def allowed(path, upstream, candidate, m8_patches=M8_PATCHES, m9_patches=M9_PATCHES):
    if path in m9_patches:
        return upstream != candidate and patch_pin(upstream, candidate) == m9_patches[path]
    if path in m8_patches:
        return (path in (LOOKUP, STRINGIFY) and upstream != candidate
                and patch_pin(upstream, candidate) == m8_patches[path])
    if candidate == upstream:
        return True
    if path == EVALUATION:
        name = b"crates/engine-base/src/evaluation.rs"
        diff = difflib.diff_bytes(
            difflib.unified_diff, upstream.splitlines(True), candidate.splitlines(True),
            b"a/" + name, b"b/" + name, n=1)
        fixture = M5_EVAL_1.read_bytes()
        return (hashlib.sha256(fixture).hexdigest() == M5_EVAL_1_SHA256
                and hashlib.sha256(candidate).hexdigest() == PATCHED_EVALUATION_SHA256
                and b"".join(diff) == fixture)
    if path == Path("lib.rs"):
        base = upstream.rstrip() + b"\n\npub mod host_entropy;"
        return candidate.rstrip() in (base, base.replace(b"mod tz;", b"mod tiers;\nmod tz;"))
    if path == Path("functions/mod.rs"):
        return upstream.count(DISPATCH_POINT) == 1 and candidate == upstream.replace(
            DISPATCH_POINT, TIER_DISPATCH + DISPATCH_POINT)
    if path == Path("tz/mod.rs"):
        return candidate == TZ_SELECTOR or candidate == b"mod os_tz;\npub(crate) use os_tz::*;\n"
    if path == RANDOM:
        imports, _, _ = upstream.partition(b"#[cfg(")
        _, start, methods = upstream.partition(b"impl<'a> Model<'a> {")
        leaf = b"fn random() -> f64 {\n    crate::host_entropy::draw()\n}\n\n"
        keyed = (b"fn random(cell: CellReferenceIndex) -> f64 {\n"
                 b"    crate::host_entropy::draw_for(cell)\n}\n\n")
        return any(candidate == imports + attr + body + start + calls
                   for attr in (b"", b"#[inline(never)]\n")
                   for body, calls in ((leaf, methods), (keyed, methods.replace(b"random()", b"random(cell)"))))
    return False


def sources(root):
    return {p.relative_to(root) for p in root.rglob("*") if p.is_file()}


def patch_controls():
    for path in (*M8_PATCHES, Path("model.rs")):
        if allowed(path, (UPSTREAM / path).read_bytes(), (FORK / path).read_bytes() + b"\n"):
            return False
    original = b"fn original() {}\n"
    patched = b"fn reviewed() {}\n"
    pins = {LOOKUP: patch_pin(original, patched)}
    return (allowed(LOOKUP, original, patched, pins)
            and not allowed(LOOKUP, original, original, pins)
            and not allowed(LOOKUP, original, patched + b"fn unrelated() {}\n", pins)
            and not allowed(LOOKUP, original + b"\n", patched, pins)
            and not allowed(STRINGIFY, original, patched, pins)
            and m9_controls())


def m9_controls():
    original = b"fn original() {}\n"
    patched = b"fn guarded() {}\n"
    path = Path("functions/statistical/any.rs")
    pins = {path: patch_pin(original, patched)}
    unpinned = {**M8_PATCHES}
    return (allowed(path, original, patched, {}, pins)
            and not allowed(path, original, original, {}, pins)
            and not allowed(path, original, patched + b"fn unrelated() {}\n", {}, pins)
            and not allowed(path, original + b"\n", patched, {}, pins)
            and not allowed(Path("functions/statistical/other.rs"), original, patched, {}, pins)
            and not allowed(path, original, patched, unpinned, {})
            and new_file_ok(path, patched, {path: hashlib.sha256(patched).hexdigest()})
            and not new_file_ok(path, patched + b"\n", {path: hashlib.sha256(patched).hexdigest()})
            and not new_file_ok(path, patched, {}))


def new_file_ok(path, candidate, pins=M9_NEW_FILES):
    return path in pins and hashlib.sha256(candidate).hexdigest() == pins[path]


def main():
    upstream, fork = sources(UPSTREAM), sources(FORK)
    extra = {Path("host_entropy.rs"), Path("tiers.rs"), Path("tz/utc_tz.rs")}
    added = {p for p in fork - upstream - extra if new_file_ok(p, (FORK / p).read_bytes())}
    bad = sorted((fork - upstream - extra - added) | (upstream - fork) | (M8_PATCHES.keys() - upstream)
                 | (M9_PATCHES.keys() - upstream) | (M9_NEW_FILES.keys() - added)
                 | {p for p in upstream & fork
                    if not allowed(p, (UPSTREAM / p).read_bytes(), (FORK / p).read_bytes())})
    tz = FORK / "tz/utc_tz.rs"
    if tz.exists() and hashlib.sha256(tz.read_bytes()).hexdigest() != "25c2a7f72c3fa879fc3c672fa2556958b4eb5075796d44703bbf023dcb5dc478":
        bad.append(Path("tz/utc_tz.rs"))
    if bad:
        print("M2 FAIL evaluator sources: restore these upstream files or remove extra hooks:")
        for path in bad:
            print(f"  crates/engine-base/src/{path}")
        return 1
    if not patch_controls():
        print("M8 FAIL evaluator patch controls: expected exact, path-bound edits only")
        return 1
    print("Evaluator sources OK (entropy leaf, mechanical tier dispatch, timezone selector, "
          f"M5-EVAL-1, {len(M8_PATCHES)} exact M8 patches, {len(M9_PATCHES)} M9 patches, "
          f"{len(M9_NEW_FILES)} M9 files; negative controls passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
