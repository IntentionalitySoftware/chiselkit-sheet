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
M9_PATCHES: dict[Path, tuple[str, str]] = {
    Path("arithmetic.rs"): ("14ba55f34b7c904e6532f252fe6b47aa8bfb206b7877da9ca5f9883682836de1",
        "a9f0b346523ed858ccc1f250c5638fb81c06fc9b0aa2e6d11c3f4976c71647f4"),
    Path("cast.rs"): ("682a9a2331dcffc7b7c6fb28626da5336bd82bb7108ed352c469db54080b9da2",
        "297c57fab3ad58d31070b79abc274bd1843000b93d08d9e82597d015097790af"),
    Path("expressions/parser/static_analysis.rs"): ("c03879818d4dfc10e12de302ef633ab34f36d449682f9b3900691c8409c006de",
        "bcd71b1718b594c7a3385f3c7e3d904faf40dc6a12fd892ef23cc264b8519607"),
    Path("formatter/dates.rs"): ("2525470f61789498d64e9f47c673c734f65abcb505d25245d997436b269f9b31",
        "ba36233d563c218a0ee4710bf5caa8cbe353c6268af8618dad0376d6d52c4a1c"),
    Path("functions/date_and_time.rs"): ("94207ec23b655f2ca6f35fc1a18da2e835b41569a499986a9c74302740682aac",
        "a137cc7a7f8d0db7d7a5c1b639d0ca80f6c63c3b5d726002ecddeb3fcb5ad17f"),
    Path("functions/engineering/bessel.rs"): ("90a15f134001919826a66da4ab96f40a6076e91b864135fa60834df09570e207",
        "a7a1bda0cf0c18f620614dba4b8312489a1d8945bd363fb6f639c1e0c920c2f3"),
    Path("functions/engineering/complex.rs"): ("ebacdeb609c911cb6f635cef753a46a772c084cc66292ed1c68cdb41d01bb591",
        "0349eaa6f2d05c6ca7dfa5888d2ada0c6597adcfe9cfcd47ae01a2de868b193a"),
    Path("functions/financial/calendar.rs"): ("b39897b2efc6936d508f3e5949e0fe22a408edd84c3f55b2b807a2bbd03f45ae",
        "c1d7253bb7489f99dccee66965fc1ce67577b0b13f2c15f9025a3cbcc62624e0"),
    Path("functions/financial/financial_depreciation.rs"): ("feef7af5603b959c2ac3ca95614f182191db992fa343b2a48c20c1fcd46c74d4",
        "dc06e8179c373ba78d8da38a2274438740fdf3ca7484045a26d17009ec99b02d"),
    Path("functions/logical/mod.rs"): ("d6f37702414acf10e3071d352b55bbd55eb0fe9b54c512d24db26a8b0c0a32f5",
        "75d9ae1cee96302e76a5548ba7ddb3dd94ed0af8a61c2ffe9fd4e955c25cc957"),
    Path("functions/lookup_and_reference/choosecols_chooserows.rs"): ("9838960a7427947b816d07610b1ce6a8f2cd45f2f402b4e6c7fb4dff4d674527",
        "aafdb9ba51ba8b617ad5536c597fe1f6e7bb66512c1e9c70d5f7530080e099e3"),
    Path("functions/lookup_and_reference/expand.rs"): ("4a9ebaa22b03ff567654bd8ff519f345cb0e8d6d5e9b85fd5996005d3baf70da",
        "1aed5604eae38a2547bb56dfeea4a7cd4c468f0a12d4548edefc98a4a8b6e825"),
    Path("functions/lookup_and_reference/mod.rs"): ("d4cb625745ac04cb3a5cca8ce4faf143d9e39e77f4e32817713749cb581487c4",
        "97d2e768e80b09d213cf693156ef14672d8e3da4efcf296e281a87e2e77d6fd0"),
    Path("functions/lookup_and_reference/wrapcols_wraprows.rs"): ("5f6e095189be6593d36b8703813cd1cd20e853965310186147af158f64daf587",
        "0890c9ca3eb09103116b81d7d6ea2cb7f1a5472b79074f2ed95f01866d377be2"),
    Path("functions/macros.rs"): ("9349480afe9317ae7d3a61a644ad99429210f18f3f0a0a2415d4703be8ccf65b",
        "796284f7e5a70ae263643bed663e718c29934ee6cb042a59095e1ae69fab8acf"),
    Path("functions/math_and_trigonometry/mathematical.rs"): ("27eb41121bd3f9db68c74c6195fa878858cc6b896091be3af76b03709b12fcfb",
        "0f4727c13e5e8f35a98996e192200f002325be8c5b741c9ff9871624506a4f1e"),
    Path("functions/math_and_trigonometry/matrix.rs"): ("807da788cf6586ce7a6e44c54d37a61721d293022e731a9fd176d01b547bfb60",
        "2657e0f1c83b539e13c43168560e8451c4f130f2ce09a7737040f87eabd4fd19"),
    Path("functions/math_and_trigonometry/mmult.rs"): ("6dc81fc2517a949e30182199942b98b6694890b6edd9b930cae04b0a72c4d4bc",
        "32d83750db5a1ef434b496946520c4969c5776e85685ff89eb0844deca9f1b80"),
    Path("functions/math_and_trigonometry/multinomial.rs"): ("26e587ec18afd1a8357464347496e8848b03795340e995787705da820d8b25c9",
        "a079527c99eccdf2fb8fec5b68f4bd41d2ca48e14c4ee00af1d89fb302a50bbe"),
    Path("functions/math_and_trigonometry/sequence.rs"): ("d675cbbfe83c082f34f4c2004bc3e540f2045c82150c99bcf37d108a247dec97",
        "57ebc37eebfb0bd0f8b14ecc7bd5e5eec01fcedbf6ff2df1136196828441af9b"),
    Path("functions/math_and_trigonometry/sum.rs"): ("ce48d6cee47a61c380984579d39def87c8dff6eb629cf128a32ae45244d52369",
        "d87390e512bdfc1847e7f763dc05c3ff3a062e18151a863e9aaf1654095bbf23"),
    Path("functions/spill_functions.rs"): ("3082a4dd3c311aeea57cee9fbac7a8311bd1e40769a649e9a2a59ac73b23ed40",
        "f664a656139f2a69af3a5b04d0d76a53c8ce2c99e94d2f3563c0c0f13e81f2c5"),
    Path("functions/statistical/count_and_average.rs"): ("15c14d0154fc80a3b0ee2bedaf63082bd931c32bfb5cbb348c6ccf4144511431",
        "b7df92df832209948cfeed6b2af6a30dbb7bfe029de7921f014e919939f5e806"),
    Path("functions/statistical/covariance.rs"): ("e9a1364476641fc28ea83f3ebd3f6d0e229c6700fb6413eea291a64979d32652",
        "4b71b7dbb65d9faace959ebbb98e774496256f4bd53be7c3413edb902dec679f"),
    Path("functions/statistical/fisher.rs"): ("479b85f4514dc6eab7685bdbe11388e1487c952c25a33f1a3364fb8602bc847d",
        "b7068a55cd6d9292dbd7414e43947efcfb277f091afa80c6b06b9f4a57f9add7"),
    Path("functions/statistical/frequency.rs"): ("008c9565108f95112bd62c3f4e8fa973c9a2ff2d3d651732c3ac5b66d09af7f0",
        "276a6cb81b7cef1c372cdefe929b121dfd18780b9199920264556ce17230dc63"),
    Path("functions/statistical/if_ifs.rs"): ("4f90a53bf919813d68a9f9c1fc0d9e601151cabefb70cf65f0a369adabae614e",
        "8373f2c98aa4a92dc9e51a7a7bf4cce74dbd00aa97e7a1bcb2c7837c7dd3c72e"),
    Path("functions/statistical/linest.rs"): ("9f58b76c1f6f75f0e85d50d22adf404c4eee43113d1dccf061a4c094f68ff763",
        "cc0176fac25416ee0668c7c5bd2b66374f873dfccaa599cdc5e5ad31478cecbf"),
    Path("functions/statistical/mode_functions.rs"): ("ffff1d756910d2e3826f62916b55a64d789355ef8337e62e9bc13c11d4b6dbd2",
        "06633a9ed0f83c9bf2bbad1f055ffb6370a325e6383de1e5a5242089298382c4"),
    Path("functions/statistical/percentile.rs"): ("d382471c5b5c84d9ae33c1c1f8c3d69b428feb9c921c241185660806d4d0596c",
        "965b1d500264028d9a3210852e2f80cafdd50a355de4dbbacef9cd0b24f63988"),
    Path("functions/statistical/permut.rs"): ("1e6d7ba5fb5e9ba6a875c3705614a000e07dcebc2cecec4024167fd5e3019cad",
        "4f30f6a1abb0eb83f052320a3546d6cc135c81e4f4fca09c415dab57918b8840"),
    Path("functions/statistical/prob.rs"): ("0c8c2ea82a5f181607444fbcf68880d8bbc37eff7da9819e997623e6ac543b84",
        "01d54b0c1ba652039abd20109d51936a184c2eb02c4f896373ee6e347401733c"),
    Path("functions/statistical/rank_eq_avg.rs"): ("720d4ebb94e80304cbc867b5acb241b7b6270f54a58046a2a2cdfe40358e690e",
        "c61ffb99f9e5920ca466a6f090680c2a82312e473ce3572eda6cd0d58c5d91f4"),
    Path("functions/statistical/t_dist.rs"): ("3b2f31ea8dd4f133623a2ab0e0f5bd276cfdef9866b8bd61dde5c2a9ed810d05",
        "cb0e6fff53d46fb64e54436a57f55ec5354767cc31cf5d1ac8eb01eb870db56c"),
    Path("functions/statistical/z_test.rs"): ("d4ed998b5330a2ebd44d21a287f3aa191ec6d93fc1e1dcc7bf9d2d0c20511cd1",
        "0b2005cfb29b1d0857c3d1bbc4830901e8e5570ae74eff2a0104e53ad339e58a"),
    Path("functions/text/string_format.rs"): ("2d1c2ae21ee9373562c31728f8e9d6d3f0a16a2973672eb13d61bc87f72a54db",
        "95fcaf27be1ea82940c32a85a05950f1fea2e2d82865d335a0953b56c2fcb48d"),
    Path("model.rs"): ("1321d75dd17bfcf020bd0a87499856cf0324e39c83a317abddacd3329cacfb34",
        "84871dd22bff91001285506645c9af1a5252512f7d8427429e4a7e2e9f6b373c"),
    Path("new_empty.rs"): ("c1ef6c62d577e9cdd3397860bd7c9682fec806367d63e355b43f0122ac60d2d9",
        "c0f330cf79fe505e111f57fcb6342b0917efef229a5c5245f59aff05949734c2"),
}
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
    for path in (*M8_PATCHES, *M9_PATCHES, Path("model.rs")):
        if allowed(path, (UPSTREAM / path).read_bytes(), (FORK / path).read_bytes() + b"\n"):
            return False
    original = b"fn original() {}\n"
    patched = b"fn reviewed() {}\n"
    pins = {LOOKUP: patch_pin(original, patched)}
    return (allowed(LOOKUP, original, patched, pins, {})
            and not allowed(LOOKUP, original, original, pins, {})
            and not allowed(LOOKUP, original, patched + b"fn unrelated() {}\n", pins, {})
            and not allowed(LOOKUP, original + b"\n", patched, pins, {})
            and not allowed(STRINGIFY, original, patched, pins, {})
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
