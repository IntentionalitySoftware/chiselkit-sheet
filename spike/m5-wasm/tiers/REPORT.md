# M5 tier slicing spike: feasibility (spike/m5-wasm-tiers, local only)

Toolchain: rustc 1.99.0, wasm-opt 132, python brotli 1.2.1 (q11, lgwin 24). Profile `wasm-size`: lto=true, codegen-units=1, opt-level="z", panic="abort", strip=true. Then `wasm-opt -Oz`, then brotli. Harness: `crates/engine-wasm-tiers`, a raw C-ABI cdylib over engine-core (exports alloc/eval_a1/out_ptr; `probe` feature adds wb_new/wb_set/wb_eval/wb_get; `xlsx` feature adds xlsx_roundtrip). All builds have 0 imports unless noted.

## Recommended design: B4 (one upstream line in evaluate_function)
- `crates/engine-base/src/tiers.rs` (new): pattern macros `tier0!`/`tier1!`/`tier2!` (everything else is tier 3), `required_tier()`, the cold stub `capability_not_installed(kind, cell)` (it returns `Error::NIMPL` with the message `CapabilityNotInstalled:tierN`; this is the single entry point for the CapabilityNotInstalled work), and `Model::tier_dispatch` (`#[inline(never)]`, a match over the installed tiers' functions, `#[cfg]`'d per tier).
- `functions/mod.rs`: +1 line, the first statement of evaluate_function: `crate::tiers::tier_dispatch!(self, kind, args, cell);`. Under `tier3_full` it expands to nothing, so the upstream token stream is unchanged. Below tier3 it expands to `if GATED { return self.tier_dispatch(..) }`, which makes the upstream 497-arm match dead, and LTO removes every impl only that match reaches.
- `lib.rs`: +1 line (`mod tiers;`). Cargo features: `tier0_calc` < `tier1_table` < `tier2_finance` < `tier3_full` (each implies the previous; default = tier3_full); `tz_db` (chrono-tz) is implied only by tier3_full; `tz/mod.rs` picks `os_tz` (tz_db) or the new `tz/utc_tz.rs` (UTC/GMT only).
- engine-core: `default-features=false` on engine-base plus pass-through tier features (default tier3_full).

## Sizes (bytes; `.wasm` = after wasm-opt -Oz, `.br` = brotli q11)
| build | tier0 | tier1 | tier2 | tier3 |
|---|---|---|---|---|
| ungated (host-agnostic patch only) | | | | 2,142,370 / **410,585** |
| B: `if required_tier(kind)>N {return stub}` guard | 2,142,850 / 410,497 (nothing dropped) | – | – | – |
| B2: guard as a `match` on the same discriminant, chrono-tz in all tiers | 1,771,642 / 332,420 | 1,980,742 / 378,409 | 2,036,061 / 387,735 | 2,142,434 / 410,253 |
| B2, chrono-tz only in tier3 | 887,596 / 260,347 | 1,097,551 / 307,302 | 1,152,870 / 316,243 | 410,253 |
| **B3/B4: own per-tier dispatch, chrono-tz only in tier3** | 549,769 / **178,008** | 694,872 / **218,807** | 709,982 / **222,454** | 2,142,362 / **410,754** |

B4 .br deltas: tier0→1 +40,799 (+22.9%); tier1→2 +3,647 (+1.7%); tier2→3 +188,300 (+84.6%). Strictly monotonic. Noise: three tier3 builds from identical source measured 410,253 / 410,585 / 410,754, a spread of about 500 B. The tier1→2 margin is about 7× that, which is thin; the other two margins are large.
- B2 prunes only partly: in tier0 the evaluate_function br_table still has 203 of 498 targets (192 KB body vs 391 KB ungated), because LLVM folds the guard switch into the dispatch only partly.
- chrono-tz costs 72,073 B .br (about 884 KB raw wasm); measured as B2 tier0 332,420 → 260,347.
- xlsx (engine-xlsx = upstream xlsx copy, package renamed, pointed at engine-base with default-features=false): tier3+xlsx is 2,677,535 / 590,050 with **6 wasm-bindgen imports**. zip 9.9 hard-depends on `getrandom` with `wasm_js` on wasm32 (`__wbg_getRandomValues` + externref xform). With `RUSTFLAGS='--cfg getrandom_backend="unsupported"'` it is 2,664,054 / **586,745 with 0 imports** (+175,991 B, +42.9% over tier3). It round-trips basic_text.xlsx and DynamicArrays.xlsx (import→evaluate→export) in node. engine-base itself has no zip/xml deps (cargo tree).

## tier0 floor (B4 tier0, twiggy on an unstripped build, code+data 619,081 B before wasm-opt)
| owner | bytes | % |
|---|---|---|
| ironcalc_base::language (bitcode decode of language.bin into `Functions` with about 500 String fields: MapDecoder 62 KB, FunctionsDecoder default/populate/drop about 40 KB, Functions::lookup 17 KB) | 123,202 | 19.9 |
| ironcalc_base::model (evaluate_node_or_union, conditional formatting 13 KB, ...) | 100,992 | 16.3 |
| .rodata (language.bin 23,922 + locales.bin 2,860 + strings and tables) | 91,962 | 14.9 |
| ironcalc_base::expressions (parser, lexer, stringify, static analysis) | 81,032 | 13.1 |
| core / alloc / std / dlmalloc / compiler_builtins | about 82,000 | 13 |
| chrono | 21,015 | 3.4 |
| formatter, locale, types, number_format, engine_core | about 50,000 | 8 |
statrs, csv and regex-lite are absent from tier0: LTO drops them once their functions are gated. The dominant fixed cost is the bitcode-decoded `language` table. The next lever, which needs an upstream change, is to keep only the English function-name table or make it a static `&[&str]`.

## Stack frames (bytes; native = pushes*8 + `sub rsp`, wasm = __stack_pointer decrement; unstripped builds)
| build | native evaluate_function | native eval_node_or_union | native eval_cell | native eval_node_in_ctx | wasm evaluate_function | wasm eval_node_or_union | wasm eval_cell | wasm eval_node_in_ctx |
|---|---|---|---|---|---|---|---|---|
| ungated | 0 (tail-call jump table) | 1064 | 344 | 72 | 6112 | 672 | 208 | 48 |
| B2 t0/t1/t2/t3 | inlined/0/0/0 | 1048/1064/1064/1064 | 344 | 72 | 4016/5168/5232/6112 | 672 | 208 | 48 |
| B3 t0/t1/t2/t3 | inlined/inl/inl/0 | 1064/1016/1016/1064 | 344 | 72 | inlined/inl/inl/6112 | **832/1984/2032**/672 | 208 | 48 |
| B4 t1 | – | – | – | – | inlined (tier_dispatch: 1488) | 672 | 208 | 48 |
The tier3 build is identical to ungated in every frame for B2, B3 and B4. Lower tiers always change *some* frame on wasm, since evaluate_function inlines different callees there and wasm has no tail calls.

## Behavioural differential (parent's cases a: k=20..400 step 20; b: n=20,40,54,64,100; every cell compared; tier1_table vs tier3_full, same wasm build path)
| design | cases differing |
|---|---|
| B2 | **0/25** |
| B3 | **11/25**: a k=120..300 and b n=40 give A3/A43 = "caught" in tier1 vs #CIRC! in tier3. The tier1 evaluate_node_or_union frame grows 672→1984, so the unary-minus recursion reaches 256 KiB sooner. |
| B4 | **0/25** |
Residual risk (unverified by any differential so far): in B4 the per-level frame for *function* nesting is tier_dispatch 1488 (tier1) vs evaluate_function 6112 (tier3). Workbooks deep enough to hit the 256 KiB limit through nested function calls can therefore still unwind at a different depth in lower tiers. Fixes: pad tier_dispatch with a `black_box([0u8; N])` calibrated to the tier3 frame and checked by a frames gate (fragile across compiler versions), or have the product's #CIRC! decision rely on depth rather than stack bytes on wasm.

## Upstream lines changed (vs oracle/ironcalc-upstream/base, beyond main's existing patches)
| file | lines | why |
|---|---|---|
| Cargo.toml | +9 / −4 | tier + tz_db features (7 incl. a comment), chrono no-default+std, chrono-tz moved to all targets and optional, js-sys/wasm-bindgen dropped |
| src/lib.rs | +1 | `mod tiers;` |
| src/functions/mod.rs | +1 | `crate::tiers::tier_dispatch!(self, kind, args, cell);` |
| src/tz/mod.rs | 8 lines replace 9 | os_tz under tz_db, utc_tz otherwise (host-agnostic patch alone: `mod os_tz; pub(crate) use os_tz::*;`) |
| new: src/tiers.rs, src/tz/utc_tz.rs | 261 + 29 | not upstream files |
Not built: A (`#[cfg]` on each arm) would need one attribute line per gated arm, ≈491 lines in evaluate_function plus a cfg'd `_ =>` arm. C (module path swaps) is 1 line per gated module, but tier0's SUM/ROUND live in math_and_trigonometry and AVERAGE/MIN/MAX in statistical, so it cannot express the function-level tier lists without splitting upstream modules. B4 is the minimum: 1 dispatch line + 1 lib.rs line.
scripts/check-m2-evaluator.py currently fails on functions/mod.rs, lib.rs, tz/mod.rs, tiers.rs and tz/utc_tz.rs. To pass, it would need to allow the exact one-line insertion before `match kind {` in evaluate_function, `mod tiers;` in lib.rs, the tz/mod.rs selector, and the two new files.

## Native tests (cargo test -p engine-base)
- default (tier3_full), B4: 3142 passed, 0 failed, 8 ignored; doc/other binary 26 passed. engine-core: 12 passed.
- lib tests failing in lower tiers (B4): tier0 1426/3142, tier1 1229, tier2 1215. In the B2 config with chrono-tz in tier1 the counts were 1426 / 1226 / 1212.

## Artifacts (machine of the parent)
- worktree ~/.capy/work/wt-tiers, branch spike/m5-wasm-tiers: 2c23f43 host-agnostic + harness, b240307 B2, bb6ef4d tz_db + engine-xlsx, 73d11a7 tz_db only in tier3 + probe, 1decea4 B3, a7616cc B4 (HEAD).
- patches: ~/.capy/work/tiers/patches/ and ~/.capy/work/patches/m5-wasm-tiers/ (0001..0006).
- results: ~/.capy/work/tiers/{results.txt, frames.txt (B3/B4), frames-B2.txt, diff-B2.txt, diff-B3.txt, diff-B4.txt, attrib-B4-tier0.txt, twiggy-*.txt, tests-B4.txt, test-tier*.txt, probe.txt}; built wasm in ~/.capy/work/tiers/out/.
- scripts: ~/.capy/work/tiers/{measure.sh, frames.sh, frames.py, fr2.py, attrib.py, run.mjs, probe.mjs, diffcase.mjs, xlsx.mjs, diff-all.sh, b4.sh}.
