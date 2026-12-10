# Status

## Upstream provenance

- Upstream: https://github.com/ironcalc/IronCalc, pinned commit `4a720464316d49ab6f00dd0365c59e8f79db8cf5` (`oracle/PINNED`).
- `crates/engine-base` is a copy of every file in `oracle/ironcalc-upstream/base` (563 files, plus `src/host_entropy.rs`): `Cargo.toml`, `build.rs`, `.gitignore`, `README.md`, `LICENSE-MIT`, `LICENSE-Apache-2.0`, `THIRD-PARTY-NOTICES.md`, `examples/` and `src/` (including `src/test/`, `src/language/language.bin` and `src/locale/locales.bin`). Licenses and notices are kept unchanged.
- Neither `engine-base` nor `engine-core` depends on anything under `oracle/`.

## Patches to engine-base versus the oracle

Verify with `diff -r oracle/ironcalc-upstream/base crates/engine-base` and `python3 scripts/check-m2-evaluator.py`. Every other file, including every evaluation, recursion, parsing and function source, is byte-identical to the oracle.

| File | Change | Why |
| --- | --- | --- |
| `Cargo.toml` | Package `name` is `engine-base` instead of `ironcalc_base`. | Cargo rejects two path packages with the same name and version in one graph (the harness links the oracle and the engine together). |
| `Cargo.toml` | Adds `[lib] name = "ironcalc_base"`. | Keeps the library crate name, so `src/`, `examples/`, unit tests and doctests compile byte-for-byte unchanged and upstream merges stay clean. `engine-core` imports it under the dependency key `engine_base`, with upstream's `mock_time` feature. |
| `src/lib.rs` | Appends `pub mod host_entropy;`. | The module the random leaf draws from. |
| `src/host_entropy.rs` (new) | A thread-local SplitMix64 stream: `reset(seed)`, `state()` and `draw()` (high 53 output bits as a binary64 in `[0,1)`), plus a unit test of the contract's seed-0 reference bits. | Host-injected, deterministic entropy, identical natively and on `wasm32-unknown-unknown`. |
| `src/functions/math_and_trigonometry/random.rs` | The two target-specific `random()` leaves (`rand::random()` natively, `js_sys::Math::random()` on wasm32) become one `#[inline(never)] fn random() -> f64 { crate::host_entropy::draw() }`. `fn_rand`, `fn_randbetween` and `fn_randarray` are unchanged. | The only entropy source; the layout is the reference one in `scripts/check-m2-evaluator.py`. |

The clock is not patched: `engine-core` enables upstream's existing `mock_time` feature and installs the batch clock with `mock_time::set_mock_time`. Timezone code is upstream's (`UTC` workbook; on wasm32 the inline-JS module runs on Node's built-in `Intl`).

## Milestone 1

Done. `engine-core` implements `docs/contracts/m1.md` (`Workbook::{new, add_sheet, set_user_input, evaluate, cell_value}` and typed `CellValue`) as a thin wrapper over `engine-base`'s `Model`: inputs go through `Model::set_user_input`, evaluation is `Model::evaluate`, and values are read with `Model::get_cell_type` + `Model::get_cell_value_by_index`. Workbook name `Book1`, locale and language `en`, timezone `UTC`, IronCalc default date system.

Verify runtimes (4 vCPU cloud machine, rustc 1.99.0, fresh clone, wall clock of `scripts/verify.sh`):

| Run | Result | Wall |
| --- | --- | --- |
| `scripts/verify.sh`, cold `target/` | exit 0 | 84.8 s |
| `scripts/verify.sh`, warm `target/` | exit 0 | 25.7 s |
| `PROPTEST_CASES=4096 PROPTEST_RNG_SEED=1850806212 scripts/verify.sh`, warm | exit 0 | 59.8 s (engine parity 17.3 s, oracle self-check 16.9 s) |

The upstream suite passes on both copies: 3141 passed, 8 ignored (upstream's own) and 26 doctests.

## Milestone 2

Done at `feat(m2): full recalc with exact change reports`, under the full-recalc contract (`docs/contracts/m2.md`, David Turner, 2026-12-10). The incremental engine (dependency graph, partial pass, fallback policy, keyed RAND sites, evaluator hooks) is preserved on branch `m2-incremental` at `b694dc7` and is not part of this build.

`engine-core` exports `Workbook`, `Edit`, `MutationDiff`, `CellChange` and `RowDelta`; `apply_batch` plus the reads `sheet_catalog`, `cell_addresses` and `cell_input`. `crates/engine-store` is the native reference SQLite adapter (`SqliteStore::{open, append, load}`) with exactly the `tx`/`op` schema; `rusqlite` (bundled) is a `cfg(not(target_arch = "wasm32"))` dependency and the crate body is `cfg`'d out on wasm. It is unchanged in this revision.

How a batch runs (`crates/engine-core/src/lib.rs`):

1. The whole batch is validated first (seed `<= i64::MAX`, nonzero unused sheet IDs, IronCalc's sheet-name rule and case-insensitive uniqueness, target sheets existing by then, M1 coordinate bounds). An invalid batch changes nothing and consumes no `tx_id`.
2. The typed value of every cell IronCalc stores, on every sheet, is snapshotted.
3. The batch clock is installed with upstream's `mock_time::set_mock_time`, and the entropy stream is reset to the batch seed, both before the first operation. Both are scoped to the batch: when `apply_batch` returns, by success, error or unwind, the thread's previous clock and stream state are restored, so neither leaks into another workbook (whose metadata upstream timestamps from the mock clock) or a later operation.
4. Operations go to IronCalc in order: `insert_sheet(name, end, Some(id))` per append (which reparses and evaluates, as upstream does) and `set_user_input` per set. Then upstream `Model::evaluate()` runs, on every success, including empty batches.
5. All stored cells are snapshotted again. `changed_inputs` holds each distinct set address, from its pre-batch to its committed value. `recomputed_dependents` holds every other address in the union whose typed value moved (numbers compared by bits), with absent cells counting as blank. Both are sorted by `(sheet_id, row, col)`. `formula_hash` is FNV-1a-64 of the post-batch authored input when that input starts with `=` and IronCalc stored the cell as a formula, else `null`. The literal `=` is stored as text, so it has no hash; neither do `'=…`, a leading space, or `+`/`-` input, which is not `=`-prefixed even when IronCalc parses it as a formula.
6. The canonical JSON has exactly `tx_id`, `changed_inputs` and `recomputed_dependents`; there is no `stats` member. The `RowDelta` journals the ops as submitted, with clock and seed.

Nothing in `engine-core` inspects formulas or decides what to evaluate. Reads never evaluate.

### Single-edit latency (`scripts/m2-bench`)

Machine: Capy cloud VM, 4 vCPU AMD EPYC (x86_64), 15 GiB RAM, Ubuntu 24.04. Toolchain: rustc 1.99.0, Node v24.22.3, wasm-bindgen 0.2.130. Both builds use Cargo's default `--release` profile. Each book has 10,010 formulas. One load batch, then 10 warm-up edits, then 100 measured single-input edits. Each sample is one full `apply_batch` (full `evaluate()` plus diff and delta). Percentiles are nearest rank. WASM ran under Node through `wasm-bindgen --target web` + `initSync`, using Node's built-in `Intl` and `performance.now()`. No browser shims or polyfills were installed. Two consecutive runs on an otherwise idle machine, at local revision `44b8bfb`. Its engine tree is identical to the final commit; only this file differs.

| Target | Book | p50 ms (run 1 / run 2) | p95 ms (run 1 / run 2) |
| --- | --- | --- | --- |
| native release | `dag-large-diamonds` | 3.762 / 3.856 | 3.867 / 4.129 |
| native release | `dag-large-ladder` | 3.807 / 3.915 | 4.298 / 4.255 |
| wasm32 release, Node | `dag-large-diamonds` | 6.194 / 6.260 | 7.317 / 6.564 |
| wasm32 release, Node | `dag-large-ladder` | 6.109 / 6.225 | 6.184 / 7.918 |

For comparison, CHIS-14 measured the old incremental engine at `9022294` with the same harness: native 5.461/5.920 ms (diamonds) and 4.837/5.660 ms (ladder); WASM 8.009/9.989 ms and 6.673/7.346 ms. The incremental engine evaluated about 10 cells per edit but paid for graph and policy bookkeeping. Full recalculation is faster at this size.

### Verify (4 vCPU cloud machine, rustc 1.99.0, warm `target/`)

| Run | Result | Wall |
| --- | --- | --- |
| `M2_SEED=146606 PROPTEST_CASES=512 PROPTEST_RNG_SEED=146606 scripts/verify.sh` (CI size, both profiles) | exit 0; 128 histories per profile; evaluator source check OK | 279 s |
| `M2_SEED=s M2_CASES=256 PROPTEST_RNG_SEED=s PROPTEST_CASES=4096 scripts/verify.sh`, s = 146606 / 942073 / 31337 | exit 0 each; 616 / 615 / 616 histories per profile | 359 / 359 / 365 s |
| `tests/m2/gate.py --profile release --history three-cell-cycle`, `abs-iferror-chain`; `--profile debug --history lazy-reader-walk-942073` | OK each | |
