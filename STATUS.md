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
| `Cargo.toml` (M5) | Features `tz_db` (default) and `tier0_calc` → `tier1_table` → `tier2_finance` → `tier3_full` (includes `tz_db`); `chrono` without default features; `chrono-tz` is the workspace crate `engine-tz` under a Cargo rename; native targets enable `num-traits/std`. Build dependency `toml`. | Tiers are Cargo features. `num-traits/std` makes statrs use std float math natively, as the referee's pristine native build does (GAMMA differed by one ULP through the libm crate). |
| `build.rs` (M5) | Also reads `tiers.toml` and generates the tier dispatch table and the name table into `OUT_DIR`, from the upstream dispatch `match` in `functions/mod.rs`. | One manifest drives dispatch, admission and artifacts. |
| `src/lib.rs`, `src/tiers.rs` (new, M5) | `mod tiers;` and the `tier_dispatch!` macro: in a lower tier every function outside it goes to one cold `#N/IMPL` stub, so the linker drops its body; in `tier3_full` the macro is a no-op. | Code size only. Capability is enforced at write time in `engine-core`. |
| `src/functions/mod.rs` (M5) | One line `crate::tiers::tier_dispatch!(self, kind, args, cell);` immediately before the original dispatch `match`. | The permitted dispatch point. |
| `src/tz/mod.rs`, `src/tz/utc_tz.rs` (new, M5) | The selector: `os_tz` with `tz_db`, the spike's UTC-only backend without it. | Lower tiers carry no timezone database (NOW/TODAY are tier3 only). |
| `src/host_entropy.rs`, `random.rs` (M5) | `random(cell)` calls `host_entropy::draw_for(cell)`: with a key installed, a SplitMix64 stream keyed by (seed, transaction, stable sheet ID, row, col) with a per-cell draw ordinal; otherwise the M2 sequential stream. | Per-cell keyed draws: unrelated formulas cannot move a cell's stream. |
| `src/evaluation.rs` (M5-EVAL-1, fix round 1) | Exactly `scripts/m5-eval-1.patch` (patch SHA-256 `444b8b16…d18c`, resulting file `af5a0b79…65ed`), every hunk behind `feature = "tier0_calc"`: (a) `sheets_with_formulas` yields sheets in stable `sheet_id` order; (b) a read of an `Evaluating` cell already in `circular` returns `#CIRC!` without marking a new loop; (c) `run_top(…, replayed)`: a replayed pinned cell still runs its formula (it stores `#CIRC!` afterwards), a fresh pinned cell does not; (d) `run_top` first calls `host_entropy::begin_run(cell)`. The zero-tier build keeps upstream behavior and upstream's stack frames: the zero-tier evaluator unwinds on stack bytes, so (c) adds no local (a first version's `let pinned` grew the debug `run_top` frame from 504 to 520 bytes and moved an M2 unwind point). | The executed-read rule of `docs/contracts/m5.md` is a property of the traversal: root order, re-reading a pinned formula, and a replay cutting a pinned formula's remaining reads all decided membership, and a replay re-consumed draws. Ruled by Noggin (option A), allowlisted by CHIS-46. |
| `src/host_entropy.rs` (fix round 1) | `begin_run(cell)` drops that cell's draw ordinal. | A formula replayed after an unwind or restart draws from ordinal 1 again. |

The clock is not patched: `engine-core` enables upstream's existing `mock_time` feature and installs the batch clock with `mock_time::set_mock_time`. Timezone code is upstream's `os_tz` on every target, over the workspace crate `engine-tz`; on wasm32 the clock and zone names are mapped to what pristine wasm's `Intl` gives (Milestone 5, fix round 1).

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

Nothing in `engine-core` decides what to evaluate. Reads never evaluate. (M3 reads stored formula parses after a batch commits, for lineage only.)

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

## Milestone 3

Done at `feat(m3): complete milestone 3` against `docs/contracts/m3.md`, `m3-lineage.md` and `m3-integrity.md` (gate `80b06f0`). `engine-base` is unchanged: the patch table above is still exactly the M2 entropy leaf. There is no new accessor and nothing in the evaluation or recursion path. `scripts/check-m2-evaluator.py` reports OK.

`engine-core` adds `Workbook::{with_schema, trace_cell, verify_integrity}` and the public types `Addr`, `LineageProof`, `LineageNode`, `Reads`, `IntegrityFlag` and `IntegrityKind`. `LineageNode.formula` is `Option<Arc<str>>` and `reads` is `Reads` (shared `Arc<[Addr]>`, `as_ref() -> &[Addr]`). Proofs and flags serialize to the canonical wire bytes. M2 hashes, diffs and journal bytes are unchanged.

How it works:

1. **Schema.** `with_schema` builds an empty book, appends the catalog with upstream `insert_sheet(name, end, Some(id))`, and installs workbook names with `new_defined_name`. This is setup, not a batch: the first `apply_batch` is tx 1.
2. **Journal state** (`apply_batch`, after a successful commit):
   - Each set address records the committing tx (`last_tx`), including clears and same-value writes.
   - An override witness is added when a set address's **pre-batch** stored cell was a formula and its post-batch input is a literal (IronCalc's formula identity, `Cell::get_formula`). Witnesses that are no longer literals are dropped.
   - Replaying the journal through `apply_batch` rebuilds the same state.
3. **Lineage graph** (`crates/engine-core/src/lineage.rs`). Built lazily by the first `trace_cell` or `verify_integrity` after a commit (a `OnceLock` that every commit resets), from the stored parses IronCalc already keeps in `Model::parsed_formulas` (relative axes are offsets from the cell). It is outside the evaluator, from formula structure and committed values:
   - References are coordinates until a value consumes them. A consumed rectangle expands to every coordinate, blanks included.
   - Workbook names resolve through their own expression and are not nodes.
   - Selectors read only what IronCalc evaluates on the committed state, and **IronCalc decides it** (red-team round 2, below): `IF` its predicate and the selected arm (both arms for an array predicate); `CHOOSE` its index and the chosen argument (as a reference when that argument is one); `IFERROR`/`IFNA` the value, and the fallback when the value is a handled error or an array; `SWITCH` the subject and cases up to the first match or error, then that result or the default; `IFS` the conditions up to the first true or failing one and its value. A call IronCalc rejects for its number of arguments reads nothing. When IronCalc's answer cannot be trusted the first argument is still read and every other one is a *possible* read (see below).
   - `INDIRECT` reads its text inputs plus the rectangle IronCalc resolved it to (coordinates from IronCalc; the sheet from the text through IronCalc's lexer, and the two must agree).
   - `OFFSET` reads its offsets and dimensions until the first one IronCalc rejects, plus the rectangle IronCalc computed on the base's sheet, never the base.
   - Range and intersection operators accept expression endpoints. `ROW`/`COLUMN`/`ROWS`/`COLUMNS`/`ISREF` take coordinates only.
   - An occupied `SpillCell` reads its anchor.
   - The walk (`Resolver::eval`) computes no values. Every question it has (which arguments a selector evaluates, where a dynamic reference points, whether a call has a valid number of arguments) is a probe formula that IronCalc evaluates on a frozen scratch copy (`probe.rs`), so predicates, offsets and address expressions read and contribute active `SUM` rectangles exactly as a top-level formula does. Nested in a predicate or offset they are evaluated by IronCalc as written.
   - Every vertex's proof node (typed value, verbatim authored formula, sorted deduplicated reads, `last_tx`) is materialized when the graph is built, in address order, with a CSR edge list.
4. **`trace_cell`.** Validates the address, then runs a DFS with a visited bitset over the CSR. It emits the closure in address order by scanning the bitset and clones the prebuilt nodes (Arc refcounts only). An address with no stored cell and no reader is a single blank leaf carrying its journal stamp.
5. **`verify_integrity`.** Every flag is computed from the current committed state; sorted, deduplicated wire flags.
   - **FormulaOverrideDetected:** journal witnesses, plus literals whose two immediate neighbors on one axis are stored formulas with the same copy-relative template. The template is the authored operator tree in canonical form: grouping parentheses and whitespace are gone, sheet qualifiers and names compare without case, each A1 axis is absolute or relative to the cell, and a compact range token equals the range operator over the same authored endpoints (`A1:B1` = `A1 : B1` = `(A1):B1`). IronCalc's parser drops a unary plus and reorders compact corners, so the formula is parsed again with each unary plus spelled as a minus (kept as a node over exactly its operand) and the pre-order walk restores each sign and each range token's authored corners. A formula that does not parse compares by its copy-relative token stream.
   - **OrphanNumericRow:** for each distinct rectangle that is a direct reference argument of an active `SUM`, the numeric literals on the rows just above and below within its columns, when none of them has an inbound read.
   - **CircularReference:** iterative Tarjan SCCs over formula and spill vertices: every nontrivial component and every self-loop. Values such as `#CIRC!` are never consulted.

### Trace latency (`scripts/m3-bench` timing, dedicated runs)

Machine: Capy cloud VM, 4 vCPU AMD EPYC (x86_64), Ubuntu 24.04, rustc 1.99.0, Cargo default `--release`. Workload as gated: `M3_SEED=73`, every nominated KPI target plus 384 random formulas and 128 random literals per book, shuffled, no warm-up. Each sample spans the `trace_cell` call to the materialized proof. Percentiles are nearest rank. p50 comes from a scratch copy of `tests/m3/gate.py` that also prints the median; the gate itself prints `n`, p99 and max. Two consecutive runs on an otherwise idle machine, at `1800d1c` (same trace code as the final commit).

| Book | n | p50 ms (run 1 / 2) | p99 ms (run 1 / 2) | max ms (run 1 / 2) |
| --- | --- | --- | --- | --- |
| budget-vs-actuals | 531 | 0.0016 / 0.0012 | 0.0087 / 0.0029 | 0.93 / 0.72 |
| cap-table-waterfall | 529 | 0.0886 / 0.1719 | 0.3114 / 0.3089 | 0.34 / 0.33 |
| dcf | 534 | 0.0016 / 0.0020 | 0.0055 / 0.0059 | 1.98 / 2.15 |
| freight-tariff | 533 | 0.0010 / 0.0011 | 0.0032 / 0.0037 | 0.73 / 0.70 |
| inventory-ledger | 533 | 0.0010 / 0.0016 | 0.0040 / 0.0084 | 0.71 / 0.86 |
| loan-amortization | 528 | 0.0014 / 0.0016 | 0.0075 / 0.0112 | 1.27 / 1.34 |
| payroll-register | 534 | 0.0014 / 0.0011 | 0.0079 / 0.0066 | 0.62 / 0.60 |
| pricing-calculator | 533 | 0.0014 / 0.0014 | 0.0051 / 0.0066 | 1.05 / 1.10 |
| saas-cohort | 535 | 0.0011 / 0.0010 | 0.0035 / 0.0042 | 0.81 / 0.85 |
| three-statement | 537 | 0.0014 / 0.0014 | 0.0583 / 0.0496 | 0.93 / 0.85 |

The cap table is the slow book. Almost every lot formula reads the portfolio totals, so typical proofs carry about 4,000 nodes and the largest 8,009. The other books' maxima are a handful of KPI targets with up to 17,006 nodes (dcf `Sheet1!B4`, about 0.56 ms warm) or the first cold call. The gate is nearest-rank p99 < 1 ms per book.

Graph cost: at `f6b82f3` `apply_batch` rebuilt the lineage graph on every commit. Since red-team round 1 the graph is built by the first `trace_cell` or `verify_integrity` after a commit, so edits that are never traced pay nothing for lineage and the first query pays the build once (on `dcf`, 18,267 cells, roughly the 10 ms difference below). Replay is unchanged: the graph is a pure function of the committed state, so a lazily built graph is identical to an eagerly built one. `verify_integrity` takes 5–12 ms on these books.

### Integrity results

- Locked fixtures: zero flags on all 10 clean books. After the gate's tamper transaction (vertical and horizontal same-bit formula-to-literal overrides, an orphan numeric entry past the records sum, a two-member cycle), each book reports exactly its 4 labels: 40/40, no extras, live and after fresh-process replay.
- The five hand-labeled integrity histories (journal witnesses, copy templates on both axes, orphan bounds at the first/last rows, structural cycles including a cross-tab dynamic cycle and a self-loop, SCC merge/split) match on every transaction.
- Builder self-red-team: a scratch fuzzer that generates random multi-step histories within the referee grammar. It ran about 24,600 debug and 6,000 release scenarios, checking oracle, referee and candidate, live and replayed. Two candidate bugs were found and fixed (`f12928c`, `c6aff31`). The remaining divergences are constructs where the referee disagrees with IronCalc's own values. The candidate follows IronCalc: `INDIRECT` of text starting with `=`, a direct reference whose sheet name differs in case, `$`-anchored left endpoints before `:OFFSET(` (an IronCalc parse error), and `SUM(+ref)`.

### Verify (4 vCPU cloud machine, rustc 1.99.0)

| Run | Result | Wall |
| --- | --- | --- |
| `M3_SEED=73 M2_SEED=146606 PROPTEST_CASES=512 PROPTEST_RNG_SEED=146606 scripts/verify.sh` (CI size, both profiles), at `1800d1c` | exit 0; M2 138 histories per profile; M3 25 histories per profile; per-book p99 ≤ 0.355 ms | 814 s |
| `M2_SEED=s M2_CASES=256 PROPTEST_RNG_SEED=s PROPTEST_CASES=4096 M3_DEEP=1 M3_SEED=s scripts/verify.sh` (deep), s = 73 / 942073 / 31337, at `c6aff31` (engine tree identical to the final commit) | exit 0 each; M2 626 / 625 / 626 histories per profile; M3 83 histories per profile, n ≈ 1,040 per book; worst per-book p99 0.182 / 0.141 / 0.071 ms (cap-table) | 861 / 933 / 630 s |

### Red-team round 1 (CHIS-26)

Fixed at `493b856` and `9273394`; the engine tree is unchanged by the STATUS-only commit `fix(m3): pass red-team round 1`. `engine-base` is still untouched and `scripts/check-m2-evaluator.py` reports OK.

| Failure | Root cause | Fix |
| --- | --- | --- |
| `IF(SUM(A1)>0,B1,C1)` cited C1; `INDIRECT("B"&SUM(A1))` and `SUM(OFFSET(B1,SUM(A1),0))` lost their destination; the orphan beside `SUM(A1)` was missed | The selector interpreter returned `Unknown` for `SUM`, the comparison then returned its *known* operand, and scalar collection discarded `SUM` rectangles | One value walk collects reads and rectangles and computes values; `Unknown` always propagates; `SUM`, `MIN`, `MAX`, `AVERAGE`, `ROUND`, `ABS`, `AND`, `OR`, `NOT`, `SWITCH` and `IFS` follow IronCalc |
| `A1=IF(0^0,A1,17)` flagged as a cycle | `^` used Rust `powf` (`0^0 = 1`), so the interpreter chose the self-reading arm; IronCalc returns `#NUM!` and evaluates no arm | IronCalc's `power` semantics; an error predicate still selects nothing, so the SCC is over active edges only |
| 260/4,110 structural overrides missed (`SUM(A3 : B3)`, `SUM((A3):B3)`) | Templates compared IronCalc's node kinds, where a compact range token and the range operator over the same endpoints differ | Canonical authored template: both spellings are one range node over the authored endpoints |
| False override between `=+(1+2)` and `=+1+2` | Unary plus was compared by token position after IronCalc dropped it, losing its operand | Reparse with each unary plus spelled as a minus; the pre-order walk restores the sign over exactly its operand |

Edit latency (`scripts/m3-edit-bench`, release, `dcf`, 100 timed single-input edits after 10 warm-ups, same machine, back-to-back runs; the M2 base `80b06f0` column is that run's own baseline):

| Build | M2 base p50 / p95 ms | M3 bound names p50 / p95 ms | M3 original schema p50 / p95 ms |
| --- | --- | --- | --- |
| eager graph in `apply_batch` (these fixes) | 12.710 / 15.970 | 21.822 / 30.572 | 24.780 / 33.904 |
| lazy graph (final) | 11.352 / 11.492 | 10.828 / 15.262 | 13.295 / 14.602 |

The diff stream SHA-256 is identical in all four M3 runs. The graph build moved to the first query after a commit, so in the gate's bench the first timed `trace_cell` of each book now includes it (`max` 5–57 ms); every other sample is a warm walk, and per-book p99 is unchanged.

| Run (at `9273394`) | Result | Wall |
| --- | --- | --- |
| `M2_SEED=s M2_CASES=256 PROPTEST_RNG_SEED=s PROPTEST_CASES=4096 M3_DEEP=1 M3_SEED=s scripts/verify.sh`, s = 73173 (this VM) / 582413 / 73 (fresh 4 vCPU VMs) | exit 0 each; M2 626 histories per profile; M3 83 histories per profile; red team `lineage=0 integrity=0` in both profiles; integrity campaign "All integrity reports exact" (411/411 planted flags per book, zero on clean variants); locked-book p99 ≤ 0.226 ms, larger seeded ledgers p99 ≤ 0.664 ms (cap-table) | 1,119 / 1,257 / 1,241 s |
| `scripts/m3-integrity-campaign.py --profile release --seed 73173` (CHIS-26's failing run) | "All integrity reports exact" | 96 s |
| CI on chiselkit-sheet#3 at `493b856` and `9273394` (push and pull_request) | green | |

### Red-team round 2 (CHIS-28): IronCalc decides

David's ruling (2026-12-10): stop re-deriving IronCalc's values to work out which branch a selector took. Fixed at `8d3f6b3`; this STATUS-only commit leaves the engine tree unchanged. `engine-base` is untouched (the patch table above is still only the M2 entropy leaf), there is no hook in evaluation or recursion, and `scripts/check-m2-evaluator.py` reports OK. M2 hashes, diffs, journal bytes, SQLite deltas and replay are unchanged: nothing below runs at commit time or touches the real model.

| Failure | Root cause | Fix |
| --- | --- | --- |
| `Z1=IF(1E200*1E200,Z1,17)` claimed a read of Z1 and a cycle (and `+`, `/`, `SUM`, `AVERAGE` overflow alike) | The lineage interpreter let infinity through as a truthy number; IronCalc turns a nonfinite node result into `#NUM!` | No interpreter: IronCalc evaluates the predicate |
| `IFERROR(IFNA(INDIRECT(A1),J1),Z1)` with `A1=#N/A` cited Z1 (also via `OFFSET`, and `OFFSET(CHOOSE(..))`) | A failed reference became an absent rectangle, read as `#REF!`, losing the `#N/A` IronCalc propagates | IronCalc evaluates the `IFNA` test itself |
| `IFERROR(MIN(),Z1)` / `MAX()` invented a cycle | The interpreter treated zero arguments as an arity error; IronCalc returns 0 | IronCalc evaluates it |
| Text/boolean `AVERAGE`, invalid numeric text in `SUM`/`MIN`/`ABS`, and the five out-of-grammar predicates (`ISNUMBER`, `LEN`, `MATCH`, `SUM(SEQUENCE())`, `ABS("$1,200")`) read both arms unlabelled | Each was a rule the copy missed or could not know | IronCalc evaluates every predicate, whatever its functions |
| Templates: `=Data!A4` vs `=dAtA!A6`, `LAMBDA` parameter case, opaque tails | The comparator kept the parser's resolution wrapper, compared parameters case-sensitively, and appended the whole formula after a lex failure | Compare the authored qualifier case-folded for resolved and unresolved references alike; fold parameter case; keep only the unlexable suffix as opaque text |

How it works (`crates/engine-core/src/probe.rs`, `lineage.rs`), on the first `trace_cell` or `verify_integrity` after a commit, cached until the next:

1. **A frozen scratch copy.** The workbook is cloned and every formula, array anchor and spill cell becomes the constant IronCalc last computed for it (number, boolean, text, error). The copy has no real formula left, so `Model::evaluate` on it computes only the probes, and every probe reads exactly the committed values. Clock and entropy state are restored afterwards. Nothing is copied when no formula has a selector, a dynamic reference or a function call.
2. **Probes are IronCalc ASTs.** Each question is built from the formula's own stored parse (no re-parse, no stringify), planted on a scratch sheet at the formula's row and column so relative references, `ROW()`, `COLUMN()` and implicit intersection see the same position:
   - `IF(p,..)`: `IF(TYPE(p)=64,0,IF(p,1,2))`; 0 is IronCalc's array path, which evaluates both arms.
   - `CHOOSE(i,..)`: `IF(TYPE(i)=64,0,CHOOSE(i,1,..,n))`.
   - `IFERROR(x,..)` / `IFNA(x,..)`: whether `x` is an array, a handled error or a value, using `TYPE` and `IFNA` itself.
   - `SWITCH`, `IFS`: one probe per case or condition, so IronCalc says where it matched or failed.
   - `INDIRECT` / `OFFSET`: the error or `MIN(ROW())`, `MIN(COLUMN())`, `ROWS`, `COLUMNS` of the reference; for `INDIRECT` also its text, which names the sheet (IronCalc's lexer; it must agree with IronCalc's coordinates); for `OFFSET`, which argument IronCalc rejects first.
   - Arity: one call per function and argument count over zeros; IronCalc's "Wrong number of arguments" error means the call reads nothing.
   - Nested `INDIRECT` inside a probe is replaced by what it resolved to in an earlier round (on a scratch sheet unqualified text would name that sheet); formula names are inlined for the same reason.
3. **Exact vs possible.** An answer is not trusted when its probe contains a volatile or sheet/formula-identity function (`RAND`, `RANDBETWEEN`, `RANDARRAY`, `NOW`, `TODAY`, `SHEET`, `SHEETS`, `CELL`, `INFO`, `ISFORMULA`, `FORMULATEXT`, `HYPERLINK`), a `LET`/`LAMBDA` variable, a table or a dynamic spill operator, when its deciding arguments read a member of the cell's own static cycle (the graph with every arm; such a value may have been unfinished when IronCalc read it) or a `#CIRC!` value, or when the probe answers outside its expected set. Then the deciding argument is read and every other one is a **possible** read. Possible reads never confirm a `CircularReference`, never suppress an orphan and add no `SUM` rectangle.
4. **API.** `trace_cell` stays exact and its bytes are unchanged; when the closure contains a node with possible reads it declines with an error naming `trace_cell_possible`. `trace_cell_possible` returns `PossibleProof`: per node `reads` (confirmed), `possible_reads` and `certainty` (`"exact"` / `"conservative"`). `IntegrityFlag` gains `certainty: Certainty`; exact flags serialize exactly as before, and a cycle that exists only through possible reads is reported with `"certainty":"possible"`.
5. **Removed:** the value interpreter (`Sv`, IronCalc's `^`, `ROUND`, comparison and coercion copies, `SUM`/`MIN`/`MAX`/`AVERAGE`/`ABS`/`AND`/`OR`/`NOT` evaluation and the hand-written arity table). The only IronCalc rules lineage still applies itself are structural: reference geometry, implicit intersection, spill ranges from the stored anchor, the range operator's span (contract), and that a selector's control arguments are its first (and `SWITCH` cases / `IFS` conditions).

Trace latency on the locked books, same 4 vCPU VM, `M3_SEED=73`, `scripts/m3-bench` back to back. Per-book p99 is unchanged; **max is the first trace after the commit**, which now pays for the scratch copy and its probe evaluation once:

| Build | worst per-book p99 | max = first trace after the commit, per book | dcf first trace |
| --- | --- | --- | --- |
| `d3c6c54` (interpreter) | 0.145 ms (three-statement) | 5.3–12.5 ms | 12.5 ms |
| `8d3f6b3` (IronCalc decides) | 0.171 ms (three-statement) | 9.5–28.7 ms (an earlier solo run: 8.9–19.1 ms) | 28.7 ms (19.1) |

So the first query after a commit costs about 4–16 ms more on these 10k–18k-cell books; every later query is a warm walk.

Deep gate runs on the final engine tree:

| Run (`M2_CASES=256 PROPTEST_CASES=4096 M3_DEEP=1`) | Result | Worst p99 (locked / larger) | First trace (max) | Wall |
| --- | --- | --- | --- | --- |
| fresh seed 269629049 (all three seeds), this VM | exit 0; M2 debug=0 release=0 evaluator=0; red team 0/0 both profiles; round 2 `selectors=0 templates=0 lazy=0` both profiles | ≤ 0.2 ms | ≤ 40 ms | 1,303 s |
| CHIS-28 Mac seeds (M3 145479413141, M2 91885533062, proptest 190431935), fresh VM | exit 0, same lines | 0.200 / 0.422 ms (cap-table) | 10–23 / 19–40 ms | 1,385 s |
| CHIS-28 Ubuntu seeds (M3 30481862991, M2 98275031317, proptest 9710136), fresh VM | exit 0, same lines | 0.082 / 0.141 ms (cap-table) | 6–13 / 13–31 ms | 1,012 s |
| CI on chiselkit-sheet#3 at `8d3f6b3` | green | | | |

### Red-team round 3 (CHIS-31) and static integrity (David, 2026-12-11, "Go static")

`engine-base` is still unchanged (patch table above). There are no evaluator or recursion hooks. `check-m2-evaluator.py` passes. M2 hashes, diffs, journal and replay are unchanged. Two changes, each with its root cause.

**`verify_integrity` is static** (`integrity.rs::StaticGraph`, `lineage.rs::static_mentions`). It no longer touches the probe graph, the scratch copy or committed values, except to check that orphan candidates are numbers. This supersedes the integrity paragraphs above.
- Each stored formula's parse is walked once. It records every rectangle it mentions: every arm and argument, range interiors, whole rows and columns, union areas, and the geometric overlap for the space operator. `@` keeps its operand area, `A1#` mentions A1, and `INDIRECT`/`OFFSET` mention their arguments (OFFSET's base included) but never a computed destination.
- Workbook names are expanded recursively. A name repeated on the expansion path is cut. LET bindings and LAMBDA parameters are lexically scoped and shadow workbook names. Named functions are followed into their stored body.
- It also returns the statically known direct `SUM` rectangles: references, names, unions, overlaps, every reference-valued alternative of `IF`/`CHOOSE`, and LET aliases and results.
- Cycles are the SCCs (more than one member, or a self-edge) over formula vertices. There is an edge to every formula inside a mentioned rectangle, found through a per-sheet row index. Orphans are the numeric literal groups on the rows bordering each distinct `SUM` rectangle that no mentioned rectangle covers.
- There is no `certainty:"possible"` integrity flag any more. Previously, cycles, orphans and SUM boundaries came from the active-read graph, which the new contract rejects.

**Probe fixes for `trace_cell` / `trace_cell_possible`** (`lineage.rs`, `probe.rs`), all still "IronCalc decides":
1. **Formula identity.** Freezing turned formulas into literals, so upstream `cell_is_subtotal` no longer saw nested SUBTOTALs. The complete list of evaluation-time readers of formula identity or metadata in the pinned source is:
   - `SUBTOTAL`: `cell_is_subtotal` and the syntactic skip of nested SUBTOTAL arguments;
   - `ISFORMULA` and `FORMULATEXT`: `get_cell_formula` and `get_english_cell_formula`;
   - the spill operator: `Worksheet::get_cell_spill` and the anchor `#CIRC!` check;
   - `CELL` and `INFO`.

   Found by grepping `functions/`, `evaluation.rs`, `model.rs` and `cast.rs` for `get_formula`, `get_cell_formula`, `parsed_formulas`, `Cell::*Formula` and `SpillCell`. There is no `AGGREGATE` upstream. How each is handled:
   - A SUBTOTAL probe is unfaithful when any stored formula is a SUBTOTAL call. SUBTOTAL reads also skip nested SUBTOTAL calls and SUBTOTAL-formula cells, as upstream does.
   - ISFORMULA, FORMULATEXT, CELL and INFO stay unfaithful.
2. **Unsettled addresses.** An `INDIRECT`/`OFFSET` whose arguments cannot be translated, such as a volatile selector, is now probed once per variant. Each untranslatable selector becomes each value it can return, and a nested reference becomes each of its candidates. Variants are taken only under operators and other enumerated selectors, so a dropped error variant can only drop destinations, and there are at most 64.
   - IronCalc resolves every variant. All the rectangles are possible reads (`Target::Candidates`), and `trace_cell_possible` takes its closure over them.
   - With no enumerable set, the vertex is marked `wild`, and `trace_cell_possible` declines with a diagnostic instead of returning a list that is not a wildcard.
   - The old `Ref::Unknown` added no destination at all.
3. **Orphans.** This was dropped from the probe work by the static ruling. A formula that mentions a cell vetoes the orphan, on any branch.
4. **Syntax-preserving translation.**
   - `ISREF` (upstream `gives_reference`) is answered from its argument's node kind. An argument it never evaluates is kept verbatim in the probe and has no reads. One it evaluates must translate unchanged, or the probe is unfaithful.
   - A spill operator over a scalar formula is the one-cell source (`get_cell_spill`). Over a `#CIRC!` anchor it is unfaithful.
   - An inlined name whose root is a reference, union, intersection or SUBTOTAL call is unfaithful.
   - `IFS` over an array condition is unanswered instead of spilling on the scratch sheet.
5. **INDIRECT conversion.** The text probe was `TYPE`-based, so `A1:A1` and a nested INDIRECT read as "". It is now `HYPERLINK(arg)`, the same stock `get_string` that INDIRECT applies: when it errors, the mode argument is never read.
   - The sheet comes from `CELL("filename", x)`, IronCalc naming the reference's sheet; the probe's scratch sheet stands for the formula's own sheet. The lexer/coordinate cross-check is gone, so R1C1 and A1 text resolve exactly.
   - Failure is detected with `ROWS(x)`, which reads no value; `TYPE` read a one-cell target's value.
   - `PROBE_ROUNDS = 8` is replaced by rounds that run until no site waits. Each round answers every site whose nested sites are answered, so the bound is the deepest nesting plus one. A probe is removed from the scratch sheet once answered.
6. **Implicit intersection.** This now mirrors upstream `implicit_intersection`: a one-cell range, else the formula's row first (the range must then be one column wide), else its column (it must then be one row high). A rejected intersection reads nothing.

The scratch sheet ID is now the smallest ID no sheet has, found by checked counting, independent of the largest user ID. `Scratch::add` returns `None` instead of overflowing.

**First-trace cost** (`scripts/m3-bench` max = the first trace after the commit, locked books, 4 vCPU cloud VM): A back-to-back A/B, run twice in alternation, at `M3_SEED=73`. Both builds use this gate; "before" is the `106c6ef` engine tree.

| Build | Run | first trace per book (min–max) | dcf | worst per-book p99 |
| --- | --- | --- | --- | --- |
| before (`106c6ef` engine) | 1 / 2 | 9.29–28.60 / 9.26–31.15 ms | 28.60 / 31.15 ms | 0.253 / 0.139 ms |
| after (`2f3a5d2`) | 1 / 2 | 9.35–19.56 / 9.02–19.69 ms | 19.56 / 19.69 ms | 0.162 / 0.122 ms |

The first trace after a commit costs no more than before; on dcf it costs about 10 ms less. Answered probes are now removed from the scratch sheet, so each nesting round evaluates only new probes. Variant enumeration adds probes only where a site was unknown before.

Deep runs, larger ledgers: first trace up to 26.8 ms on this VM, and 30.7–75.0 ms on the fresh subagent VMs while both ran concurrently.

**Verification** at engine tree `2f3a5d2` (the final commit only adds this section):

| Run (`M2_CASES=256 PROPTEST_CASES=4096 M3_DEEP=1`, both profiles) | Result | Worst p99 (locked / larger) | Wall |
| --- | --- | --- | --- |
| fresh seed 149144705805 (M2 = M3 seed), this VM | exit 0 | 0.175 / 0.279 ms (cap-table) | 1,583 s |
| CHIS-31 Mac seeds (M3 1942906281961, M2 8745361501237, proptest 71527924), fresh VM | exit 0 | 0.335 / 0.842 ms (cap-table) | 1,711 s |
| CHIS-31 Ubuntu seeds (M3 5931769301481, M2 4918261447771, proptest 1243931173), fresh VM | exit 0 | 0.124 / 0.518 ms (cap-table) | 2,419 s |
| CI on chiselkit-sheet#3 at `2f3a5d2` | green (parity debug, parity release, verify) | | |

Every run printed `M2 gate exit codes: debug=0 release=0 evaluator=0`, `M3 red team <p>: lineage=0 integrity=0 static=0`, `M3 round 2 <p>: selectors=0 templates=0 lazy=0` and `M3 round 3 <p>: context=0 metadata=0 isolation=0` for both profiles. The integrity campaign matched the original (`0/0/319/265/319/0/0`) and static (`0/0/411/331/411/0/0`) labels on all ten books.

## Milestone 4

Contract: `docs/contracts/m4.md`. `engine-base` is unchanged (patch table above); there are no evaluator or recursion hooks, and M2 hashes, diffs, journal and replay and M3 lineage/integrity are unchanged. All M4 code is `crates/engine-core/src/semantic.rs`; `lib.rs` only adds two `Workbook` fields (the verbatim schema names and the handles of the last successful describe).

New `engine-core` dependencies: `serde_json` (was a dev-dependency), `sha2 = "0.10"` and `tiktoken-rs = "=0.12.1"` (the same pin as the gate's token counter). `engine-core` still checks for `wasm32-unknown-unknown`.

### `describe_model(token_budget)`

Derived from the committed workbook only: authored inputs, spill children (occupied, never authored), IronCalc's stored formulas and the schema names. Nothing reads fixture IDs, labels or positions.

- **`s`**: the sheet catalogue in tab order. **`n`**: the `with_schema` names, verbatim.
- **Regions**: per sheet, the 4-connected groups of occupied cells (authored inputs and spill children). Cells that touch only at a corner are different regions.
- **Field row and captions**: in a region of at least two rows and columns, a leading row of authored text that is sparser than the all-text row under it is a caption, not a field. The field row is the first row below the captions. It is header-led when it has at least one row beneath it, at least two cells, and every cell is a literal, a formula that computes text (`="FY "&2028`), or a computed tick (`=K3+1`) whose references all lie in the field row itself and that stands over authored values rather than more formulas; some title must be text, unless the top-left corner is blank (a two-way grid with numeric ticks). Blank interior titles are allowed and spelled `""`. Two or more captions directly above one field row title side-by-side tables: each owns the columns from its caption up to the next caption, and its own record count.
- **Fail-safe table**: a header-less region too large to list as a panel (more than 120 per-cell handles) whose first row is authored text, literals and formulas is read as a table under that row, so its records stay addressable through `t` even when a title is not recognized.
- **Blank separators**: a header-less region below a table, in the table's first column and within its span, with only blank rows (any number) between them within that span, continues the table only when it is record-shaped: it holds a non-text value (number, formula result, spill) beside the label column. A note or caption under a table never extends `last_row`.
- **`t`**: every header-led table, `[sheet_id, header_row, first_col, last_row, authored titles]`. Spill children count toward `last_row`.
- **Statements versus ledgers**: a table is a statement when its body has a formula, every body row is labelled in its first column by authored text, the labels stay distinct once their digits are erased (`Cash` and `IFRS 16 lease liability` are lines; `Energy project 0001`/`0005`, `INV-2381`/`INV-2382` and repeated customer names are records), and it would contribute at most 120 per-cell handles. Each body cell right of the label is then `Line / Column title`: a formula is a `k`, a literal a `p`. Everything else is a ledger, addressed in full through `t` and its `f` templates; the fallback never removes a cell from `t`. The vote on copied formulas is gone: a statement may copy one revaluation down every line, and a ledger may override most of its copies.
- **Panels**: a header-less region of at least two columns. Each value cell with a literal row title in the first column is labelled by that title (`Title / <column letter>` when a row has several values): a formula is a `k`, a literal a `p`. Single-column regions (titles) emit nothing.
- **Named parameters**: every schema name that denotes one cell (see names below) holding neither a formula nor a spilled value is a `p` labelled by the name; it replaces any other label at that address.
- **`f`**: copied formulas are grouped by IronCalc's per-sheet shared-formula index (its R1C1 copy-translation identity) and array kind, then into 4-connected classes. Each class is tiled disjointly by rectangles. Four tilings are built: row runs stacked down while consecutive rows share a span, column runs stacked across, and the two greedy sweeps (right then down, down then right). The first with the fewest singletons wins. When all four strand a cell, a maximum matching of adjacent cells (augmenting paths over the bipartite grid), coalesced back into larger rectangles, is also tried; the tiling with fewer singletons, then fewer rectangles, wins. A 3×3 grid with a literal centre is four dominoes. Singletons are not templates. The anchor is the top-left authored input. Spill children are never templates.
- Arrays are sorted by tab, row and column. The digest is compact `serde_json` in the key order `s,n,p,k,t,f`. If its byte length exceeds the budget, it is counted with `o200k_base().encode_ordinary` (a token is at least one byte, so a shorter text always fits). Over budget returns `Err` and keeps the previous handles.

### `apply_semantic_patch(ops, clock_ms, seed)`

Every patch resolves against the **last successful describe**. With none, the patch (even an empty one) rejects without a transaction: the contract resolves operations and partitions the scoped diff at that describe's KPI handles, and a named write committed without them would hide moved KPIs in `other`. A later failed describe keeps the previous handles. Every operation resolves before anything is applied: `p`/`k` by exact sheet name and a unique label, `t` by table index, a unique exact header and an in-range data-row offset, and `n` by a schema name that denotes one rectangle, with nonnegative in-range offsets. Any unknown handle, ambiguity, computed name, wrong arity, non-integer index, negative or out-of-range offset rejects the whole patch with no transaction. The writes then go to M2 `apply_batch` as one batch (empty patches included). The reply is `{"tx","k","other"}` from M2's `recomputed_dependents`. KPI pairs are sorted by digest index; padded Base64 of big-endian binary64 before/after pairs when all are numbers, else M2-tagged `[before,after]` pairs. The rest is `[count, Base64 SHA-256]` over `[sheet_id,row,col,before,after]\n` records. `apply_semantic_patch_journaled` also returns the batch's `RowDelta` for persistence.

**Names**: a schema name matches as IronCalc matches names, by `to_uppercase` equality (`MASSE` finds `Maße`, `TARÍF` finds `Taríf`), and the canonical spelling is the schema's. Its cells are those IronCalc's own reading of the formula **IronCalc installed** for the name gives (read from `workbook.defined_names`, after `user_formula_to_internal` has normalized it: `(North!$B2)` is installed as `North!$B2`, `(North!B2:D3)` as `North!B2:D3`, while `=North!B2` keeps its `=`), mirrored from `Model::parse_defined_names` with IronCalc's public lexer and parser (`engine-base` stays byte-identical to upstream): a lone reference or range token naming an existing sheet (quoted names included), or else the parsed formula when it is exactly one sheet-qualified reference or range with absolute corners. Parentheses and leading spaces therefore resolve (`(Sheet1!$B$2:$C$3)`, `= Sheet1!$B$2:$C$3`), and a redundantly parenthesized lone reference is fixed whatever its `$` signs, exactly as every caller of the name reads it; `=North!B2` stays caller-relative and has no cells. `1+Sheet1!$B$2` is arithmetic over `Sheet1!B2`, not the tab `1+Sheet1`, and has no cells to write, like unions, functions, constants and relative references (which move with the calling cell).

**Durable bindings**: `resolve_binding` maps `["p"|"k",stable_sheet_id,label]` to the current `[kind,index,sheet_name,label]` handle of the last successful describe, and `["n",name]` to `["n",canonical,rows,cols,writable]`, where writable means no cell inside stores a formula or a spilled value. A `n` write to a non-writable rectangle is still an ordinary M2 write (the contract allows overriding outputs); it is just never advertised as an editable assumption. Missing, ambiguous or computed names fail closed. `schema_names()` returns the names to persist beside the journal.

### Measured tokens (candidate output, `tiktoken-rs` o200k_base in `cargo test`)

Round-one fix (CHIS-37 seeds and one fresh seed), worst over nine `M4_DEEP=1 M4_SEED=<seed> scripts/verify.sh --m4-only` release runs (90 original books each) plus a 192-book detection sweep (`red_detection.py --seed 3399387357538020082 --variants 12`):

| Population | Worst digest | Worst triple diff |
| --- | --- | --- |
| Original 90 books per run (locked + 8 variants per family) | 983 (`three-statement` variant) | 146 |
| Red-team detection books, 16 per run, 8 seeds | 461 | 117 |
| Red-team detection sweep, 192 books | 466 | 120 |
| `formula_header_budget` (10k+ cells, was 6,343 and `Err`) | 201, equal to the independent reference | 55 |

Budgets: 1,500 and 200. Seeds: 73, 3399387357538020082, 3399387357538020083, 4105275578881015801, 2677858814070152778, 2088240490759803399, 507287331556991931 and fresh 2938277984489415523. All exited 0: 0/16 detection books failed, 9/9 patch tests, spill diff OK.

Before the fix (engine tree `46d69b3`), the original population's worst was 989/139 over three runs; locked `three-statement` 873/134.

### Red-team round 1 (CHIS-37): root causes

| Defect | Root cause | Fix |
| --- | --- | --- |
| Wrong-sheet write through `1+Sheet1!$B$2` | Names were read by a private text parser that split at the last `!`, so arithmetic over `Sheet1!B2` became a reference to the tab `1+Sheet1` | Names resolve only through IronCalc's own reading of the name formula (lexer, then parser), mirrored with its public API; anything but one sheet-qualified absolute rectangle has no cells, rejects the whole batch and consumes no tx |
| Spill children offered as writable inputs; spilled tables too short | Writability only looked for stored formulas, and detection only saw authored cells | Spill children are occupied but derived: they extend regions and `last_row`, are never labels, parameters or templates, and make a name non-writable |
| Feasible books over budget or unaddressable (formula headers, statement/ledger votes, captions, blank headers, multi-row gaps, diagonal contact, side-by-side registers) | One 8-connected block per group, a literal-only first row, one same-span blank separator, and a majority vote on vertically copied formulas | 4-connected regions; caption rows and caption-segmented columns; text-valued formula titles and blank titles; any number of blank rows inside a table's span; statement = calculated body with every line named in words, ledger otherwise |
| Named write after a failed first describe | `n` ops resolved without a description and committed with no KPI partition | Patches reject until a describe succeeds, as the contract resolves every operation against the last successful describe (the safer reading); earlier handles still survive a failed refresh |
| `MASSE`/`TARÍF` canonical name `""`; `(…)` and `= …` rectangles rejected | Canonical lookup used ASCII case folding while lookup used Unicode; the text parser rejected spellings IronCalc accepts | One `to_uppercase` match, as IronCalc compares names; IronCalc's parser decides the rectangle |
| Copied cell stranded after a penultimate-row override | A single greedy right-then-down partition | Four tilings (row runs stacked, column runs stacked, both greedy sweeps); the first with the fewest singletons wins |

### Red-team round 2 (CHIS-40): root causes and fail-safe rules

Both rounds found one pattern: a detector misjudges an unusual book, and then a write escapes or handles vanish. The fix makes a misjudgement degrade to the table model instead of to a wrong write or a missing handle.

| Defect | Root cause | Fix |
| --- | --- | --- |
| `t` offset 2 of a one-record ledger overwrote the footnote below it | Any header-less group below a table, across blank rows, extended `last_row`, so the note became the last "record" and the bound check checked the wrong bound | A gap-separated group continues a table only when it is record-shaped (a non-text value beside the label column); every resolved `t` target is checked against the table's data rectangle before any write, and a batch with one bad target rejects whole |
| 10,045-cell calculated customer ledger: 110,128 tokens, `describe(1500)` rejected | Statement vs ledger rested on "no digits in any line label", so plain repeated customer names made a 2,500-line statement with per-cell `p`/`k` | Statement lines must be distinct once digits are erased (repeated names and numbered records are ledgers) and a statement may contribute at most 120 per-cell handles; otherwise the block is a ledger described by `t` plus one `f` per copied column. Now 172 / 60 tokens, equal to the reference |
| One label `IFRS 16 lease liability` removed every statement handle | The same digit rule, applied to the whole block | Digits no longer disqualify a line; only digit-erased duplicates do (`Energy project 0001`/`0005` stay a ledger) |
| `SKU \| 2027 \| =K3+1` lost the whole table | Only text-valued formulas could title a column, so the field row was refused and the block fell to the panel path | A computed tick titles its column when it reads at least one cell of its own field row and nothing else, and stands over authored values. Fail-safe: a header-less block too large to list cell by cell (more than 120 handles) whose first row is authored is read as a table under that row |
| `(North!$B2)` and `(North!B2:D3)` refused | The rectangle was read from the schema text, not from what IronCalc installs (`user_formula_to_internal` drops the parentheses) | The rectangle is read from IronCalc's installed formula; `=North!B2` stays caller-relative and `1+Sheet1!$B$2` stays arithmetic |
| 3x3 grid with a literal centre lost one copied formula | The four run/greedy tilings each strand a cell on a ring | Completeness first: when every heuristic strands a cell, a maximum matching of adjacent cells (coalesced into larger rectangles) is tried, and fewer singletons, then fewer rectangles, wins. The ring is four dominoes |

**Fail-safe rules.** (1) No write leaves verified extents: table extents end at the last record-shaped row, every target is validated before the batch is applied, and a batch with any invalid target commits nothing. (2) A failed label, header or statement rule never removes cells: statement failures fall back to the table (`t` addresses every cell, `f` every copied column), and a large unrecognized title row still yields a table. (3) Per-cell enumeration is chosen only when it is bounded; larger blocks use the table model. (4) Names bind what IronCalc installed. (5) Tilings are chosen by completeness first.

Out of scope by the red team's ruling and unchanged: the sparse all-text header (`sparse_text`) and adjacent headerless panels (`paired_panel`), both still advisory differences.

Verification (4 vCPU cloud machines, release unless noted). `M4_DEEP=1 M4_SEED=<seed> scripts/verify.sh --m4-only` exited 0 on all 15 seeds: CHIS-37's 2088240490759803399, 2677858814070152778, 3399387357538020082, 3399387357538020083, 4105275578881015801, 507287331556991931; CHIS-40's 397716848005488089, 2392658037869541230, 384629056492369397, 4475973817222002376, 1350761172645784641, 323476341041094417, 1596245936290334481, 2113947684956529522; and fresh 3840400323422124772. Each run: 90/90 original books, 0/17 detection books failed, 10/10 patch tests, spill diff OK, 0 strict round-two failures, 6/6 name tests. Also `M4_DEEP=1 M4_SEED=1350761172645784641 ... --profile debug` exit 0; small sweeps `round2_detection.py --small --seed 73 --variants 20` (0 strict failures) and `red_detection.py --small --seed 3399387357538020082 --variants 6` (0/102).

| Population (worst over the 15 deep runs) | Worst digest | Worst triple diff |
| --- | --- | --- |
| Original 90 books per run | 990 | 146 |
| Red-team detection books, 17 per run | 461 | 120 |
| Round-two layouts, 7 per run | 293 | 109 |
| `customer_ledger` (seed 73) | 172 (was 110,128 at a 500,000 budget) | 60 |

### Verify (4 vCPU cloud machine, rustc 1.99.0)

| Run | Result | Wall |
| --- | --- | --- |
| `scripts/verify.sh`, round-two fix (M2 seed 4381844527718367262, M4 seed 1950660613360342203) | exit 0, `Semantic gates: M3=0 M4=0` | 1,338 s |
| `scripts/verify.sh` (M2 seed and M4 seed 2963350656760398235 fresh) | exit 0, `Semantic gates: M3=0 M4=0` | 1,218 s |
| `M4_DEEP=1 M4_SEED=8675309 scripts/verify.sh --m4-only` | exit 0, 90 books | 176 s |
| `M4_DEEP=1 M4_SEED=3524036786510909159 scripts/verify.sh --m4-only` | exit 0, 90 books | 177 s |
| CI on chiselkit-sheet#4 at `46d69b3` | green (parity debug, parity release, semantic, verify) | |

## Milestone 5

Done under `docs/contracts/m5.md`. `tiers.toml` is the single build driver: `tier0_calc` (6 functions), `tier1_table` (+42), `tier2_finance` (+57: all 55 upstream financial functions, LET and LAMBDA), `tier3_full` (`"*"`, every remaining function including NOW/TODAY/INFO and the random functions). Only `tier3_full` has `xlsx_io = true`.

- **Admission** (`engine-core/src/capability.rs`). Before IronCalc parses anything, the direct setter, batch validation, schema names and signed writes lex each formula with IronCalc's lexer: nesting above 64 is `FormulaNestingExceeded`; the first function outside the installed tier, in input order, is `CapabilityNotInstalled { required_tier: tierN_name }`. A rejected batch changes nothing (no cell, catalogue entry, tx number, diff, delta or draw). Unknown names and text are left to IronCalc.
- **Cycles** (`engine-core/src/recalc.rs`, `integrity.rs`). Static members are M3's integrity graph (`StaticGraph::cycles()`, shared with M3, dormant branches included). Their formulas are swapped for a `#CIRC!` formula for the pass and restored after it. A real value read that re-enters an active formula pins every formula on that loop, not downstream consumers. Pins are derived again on every successful transaction.
- **Depth.** The recursion depth is a count of formulas (level budget 500 over the deepest admitted nesting + 2, at most 512), the same on every build and host, set through upstream's `Model::set_max_evaluation_depth`. Native evaluation runs on its own thread with a 1 GiB stack. No result depends on stack bytes.
- **Draws and clock.** RAND, RANDBETWEEN and RANDARRAY use the per-cell keyed stream above. NOW/TODAY read `clock_ms` and the named zone from the embedded database, never the process clock or host. On wasm32, `engine-tz` matches zone names in any ASCII case, as pristine wasm's `Intl` does; native stays exact-case like pristine native (ruled necessary by CHIS-42).
- **Published default.** `engine-core` defaults to `tier3_full` + `exact_tokens` (tiktoken `o200k_base` for `describe_model`). `tiktoken-rs` is optional; no wasm tier links it. Without `exact_tokens`, `describe_model` admits a catalogue only if its UTF-8 byte length fits the budget. A build with no tier feature replays the M1–M3 contracts.
- **WebAssembly** (`crates/engine-wasm`). An import-free C ABI (`ck_alloc`, `ck_run`, `ck_out_ptr`; `ck_xlsx_roundtrip` with `xlsx_io`) over a hand-written JSON codec. One artifact per tier plus `tier3_full + xlsx_io` (`crates/engine-xlsx`, upstream's xlsx crate on `engine-base`). 16 MiB linear-memory stack.

### Red-team round 1 (CHIS-43): root causes

1. **Keyed RAND moved under an unrelated edit.** A formula that unwound (depth budget) or was replayed after a restart kept its draw ordinal, so its next run drew from later ordinals, and which formulas unwound depended on unrelated cells. Now `run_top` calls `host_entropy::begin_run(cell)` (M5-EVAL-1 (d)), so every run of a formula starts at ordinal 1. The second `evaluate()` pass is gone.
2. **An already-pinned formula pulled its catcher into the loop.** A read of a cell that was `Evaluating` *because it was already in `circular`* was treated as a fresh loop entry and marked the reader. Under M5-EVAL-1 (b) it returns `#CIRC!` and marks nothing.
3. **Dynamic membership followed tab order.** Roots were visited in sheet-index order. M5-EVAL-1 (a) visits them in stable `sheet_id` order. Under (c) a replayed pinned formula still runs, so the reads it executes (INDIRECT/OFFSET included) are the ones that decide membership.
4. **Valid depth 64 rejected as 65.** The token precedence climber gave `@` (and `#`, `:`) the whole range. `engine-core/src/nesting.rs` is a depth walker that follows IronCalc's recursive-descent productions (`@`/`#` bind one primary, `:` takes one primary on its right, a space intersects only references, a union is one node). It stops at limit + 1, so its cost is bounded for any input. The setter, batch, schema names, signed writes and imports all use it.
5. **XLSX skipped nesting admission.** Upstream's importer built the model directly, and the engine assumed nesting 64. Now `engine-xlsx` calls `capability::admit_nesting` on every formula before it re-parses, and `engine_core::import_model` admits the whole workbook (shared formulas in R1C1, conditional-format formulas and cfvo, defined names, named functions). The evaluation-depth budget comes from the deepest admitted formula. Depth 65 returns the ABI rejection (zero bytes).
6. **WASM rejected `PST` and `+05:30`.** Pristine wasm resolves zones with ICU through `Intl`. On wasm32, `engine-tz` (`icu.rs`) now accepts what ICU accepts: `±HH`, `±HHMM` and `±HH:MM` up to 23:59 (ASCII or U+2212 minus) as fixed offsets; IANA names in any case; ICU's Java-style aliases (`PST`, `IST`, …); and the `SystemV/*` zones with their own DST rule. These were measured against Node 24 / ICU 78. Native stays exact-case chrono-tz, as pristine native is.
7. **Negative sub-second clocks gave the wrong day.** The native backend divided by 1000 toward zero. Pristine wasm reads `Date` fields, which floor to the second that contains the instant, and it reports years ≤ 0 as era years. `recalc::target_clock` makes the same mapping on wasm32 only, so `clock_ms = -1` is 1969-12-31T23:59:59.

### Artifacts (gate-measured, `tests/m5/wasm/gate.py`)

| Artifact | raw B | `.br` B | ceiling B | imports |
| --- | --- | --- | --- | --- |
| `tier0_calc` | 789,344 | 230,838 | 248,000 | none |
| `tier1_table` | 949,560 | 269,582 | 291,000 | none |
| `tier2_finance` | 1,040,101 | 286,604 | 327,000 | none |
| `tier3_full` | 2,444,169 | 457,070 | 497,000 | none |
| `tier3_full` + xlsx | 3,059,858 | 637,614 | 688,000 | none |

Evaluator frames are the same in every tier (`evaluate_node_or_union` 432, `evaluate_node_in_context` 48, `evaluate_cell` 208 bytes) and equal the ungated control.

### Host parity

Node, Bun and workerd returned byte-identical snapshots for every artifact: 41 / 45 / 46 / 53 / 53 snapshots (tier0 … tier3, tier3+xlsx); tier3+xlsx also imported, recalculated and exported two stale-cache archives. The cycle differential matched debug and release native and all four wasm tiers.

### Verify (4 vCPU cloud machine, rustc 1.99.0)

| Run | Result |
| --- | --- |
| `M5_SEED=8675309 M5_DEEP=1 M5_MULTI_HOST=1 scripts/verify.sh --m5-only` | exit 0: 50,000 refinement cases, 512 graphs × 4 tiers; `evaluator=0 wasm=0 tiers=0 cycles=0` |
| same, fresh seed 205398758289919325 | exit 0 |
| `scripts/verify.sh` on the 89c8e5a tree (M5 seed 3527420241577937277) | exit 0: `M2 debug=0 release=0 evaluator=0`, `Semantic gates: M3=0 M4=0 M5=0` |


## Milestone 6

Done under `docs/contracts/m6.md`. No change to `engine-base` or `engine-core`, and no evaluator hook. Three new crates and the Worker:

- **`engine-facade`** (generator and runtime). `generate(book, app.facade.json, budget)` parses the closed grammar, loads the book (with_schema, then every authored cell in order as tx 1), describes it within the token budget, resolves every stable key against that description, and dry-runs each write on a scratch copy to learn the one cell the engine resolves it to. It emits a self-contained bundle (`chiselkit-facade/1`: book, tools, budget and a SHA-256 over their canonical JSON) or a typed refusal:
  - `InvalidFacade`: not 3–8 tools; duplicate or reserved names (`trace_cell`, `set_cell`, `apply_batch`, `apply_semantic_patch`, `get_cell`, `describe_model` and other engine operations, case-insensitive); a schema keyword outside the enforced set (object with `properties`, `required`, `additionalProperties: false`; per property `type` number/integer/boolean/string, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `enum`, `minLength`, `maxLength`); inverted bounds; arguments without exactly one binding; one alias naming two KPIs; an unresolvable or ambiguous `p`/`k`; a name that is not one fixed writable rectangle; a write onto a formula or spilled cell or onto a declared output; two arguments of one tool writing the same cell.
  - `UndeclaredExtent`: any `t` binding, a `k` binding used as a write, an `n` offset outside its rectangle.
  - `BudgetExceeded` (or the engine's `BudgetUnverified`): the complete catalogue does not fit the budget.
- **Runtime.** `Facade` owns the workbook privately. Its surface is `load`, `restore`, `tools`, `call`, `journal`, `tx` and `state_digest`; there is no cell, edit, patch or workbook accessor. Dispatch is a lookup in the declared tools plus `trace_cell`; anything else is `UnknownTool`. A call validates its arguments against the closed schema, builds one M4 patch of `p`/`n` operations (numbers in shortest round-trip text, text always `'`-quoted, booleans `TRUE`/`FALSE`), commits it as one M2 delta with the host's edit clock and seed, and returns only that tool's KPIs as tagged M2 values from the committed state. Reads, traces and refusals commit nothing. `trace_cell` returns the engine's M3 proof for a declared alias. Restore requires the first journal entry to be the bundle's own load, replays every delta with its recorded clock and seed, and requires each to reproduce byte-identically. A running bundle describes without a budget (the generator already enforced it), so no host depends on the tokenizer.
- **`engine-facade-mcp`** (fix round 1). The one MCP message policy both hosts apply to the **raw bytes** of each message: `route(bytes)` answers everything outside the four protocol requests itself (parse errors `-32700`; valid JSON that Rust cannot represent, such as a lone surrogate, a number beyond f64 or nesting beyond 128, as `-32602` under the request's own ID, found by an iterative grammar scan; batches and malformed envelopes `-32600`; messages over 1 MiB; every other method `-32601`; notifications silently) and hands `initialize`, `ping`, `tools/list` and `tools/call` on as one canonical message without `_meta`. `Endpoint` serves those four with rmcp's own model types and legacy result shaping, so its bytes are rmcp's.
- **`engine-facade-cli`** (rmcp 3.13.0). `generate` writes the bundle atomically or ends stderr with the JSON refusal and exits 1. `stdio --bundle --host [--journal file.jsonl]` serves MCP 2025-06-18 over NDJSON stdio with only the tools capability: each stdin line goes through `route`, and rmcp (`serve_directly`, no forced handshake, like each stateless HTTP request) serves the canonical protocol requests. With `--journal` it appends every committed delta (the load included) and restores from it on the next start.
- **`engine-facade-wasm`** (wasm-bindgen 0.2.130, `--target web`, no tokenizer). Exports only `facade_new`, `facade_restore`, `facade_tools`, `facade_call`, `facade_journal`, `facade_journalSince`, `facade_stateDigest` and binding glue. `facade_call` takes one message's raw bytes and returns the response text (empty for none). The constructor and `facade_restore` take the raw `host.json` text, which Rust parses (`engine_facade_mcp::HostConfig`, shared with the CLI), plus the live clock and eight entropy bytes for unconfigured inputs. `facade_stateDigest` is empty unless `host.json` asks for an audit, which is how the Worker learns it without a new export.
- **`facade/worker/`** (`npm ci && npm run build`). Builds the WASM, builds `wasm-bindgen-cli` at the pinned version into `target/m6-tools` if absent, and bundles `src/index.ts` with esbuild into `dist/worker.mjs` importing `./facade.wasm`. The Worker routes only `POST /mcp/<workbook-id>` to `FacadeObject`, a SQLite Durable Object keyed by workbook ID. The object frames Streamable HTTP (stateless, JSON responses, `202` for notifications; `406`/`415`/`400` for bad `Accept`, `Content-Type` or `MCP-Protocol-Version`) and passes the body bytes (at most 1 MiB + 1) to `facade_call` unparsed: JavaScript never decodes or re-encodes a JSON-RPC message. `HOST` is a `text` binding holding `host.json`. JavaScript hands that text to Rust unparsed, and any other binding form is refused with a typed `InvalidHost` error. A load the engine refuses answers HTTP 500 with the same typed JSON the CLI ends stderr with, and journals nothing. Journal rows and the audit commitment are written in one `transactionSync`; a failed write drops the in-memory facade so the next request replays the journal.

### Fix round 1 (CHIS-61): transport parity

`{"units":-0.0}` returned negative zero over stdio and positive zero from the Durable Object: the Worker re-serialized arguments with `JSON.stringify`. The class was any JS-side JSON round trip, and more broadly two different MCP stacks (rmcp versus the TS SDK). Now no JavaScript touches a message, and both hosts decide every message with the same Rust function over the same bytes; rmcp's model types encode every response. `facade/worker/test/parity.py` sends 113 raw messages to both hosts and requires byte-identical answers and journals: signed zeros, subnormals (`5e-324`, `1e-320`, the largest subnormal), `2^53+1` as an integer and a float literal, `±f64::MAX`, `1e400`, `1e-400`, huge integers, lone and paired surrogate escapes, non-BMP text, NUL, 100,000-character strings, nesting at 5/127/128/129/1,000/100,000, every invalid envelope, unknown methods and tools, a non-UTF-8 byte and a message over 1 MiB. rmcp used to drop unparsable lines silently (a timeout, not a denial); both hosts now answer them.

### Fix round 2 (CHIS-61): full-width host seeds

With load seed `9007199254740993` (2^53+1), the DO drew a different RAND from stdio and journaled `9007199254740992`. The `HOST` `json` binding is parsed by workerd before any Worker code runs, so the seed was a rounded JS number before `BigInt` saw it. Per the gate change bdf0f73, `HOST` is now a `text` binding, and no engine value exists as a JS number: host seeds and clocks are parsed by serde_json in Rust; seeds, clocks and tx IDs live only in the Rust-encoded RowDelta `TEXT` of each journal row, which JavaScript stores and replays without parsing (`seq` is just the row ordinal); the live fallback passes 8 entropy bytes, not a number. The engine's seed domain is `0..=i64::MAX` (M2/M5 `validate`). `parity.py` loads 2^53+1 and 2^63-1, edits, restarts both hosts from their journals and edits again: every RAND matches the keyed-draw oracle, both journals are identical, and each records the exact decimal seed. 2^63 and 2^64-1 as edit seeds get identical refusals and no transaction; as load seeds, and 2^64, both hosts give the same typed refusal and journal nothing.

### Fix round 3 (CHIS-61): exact number validation

(The admission rule below was refined by the next section: acceptance now depends on the parameter type, and the facade, not `route`, reads each literal.) Both hosts advertised `exclusiveMaximum: 9007199254740993` and then refused `9007199254740992` as "above the maximum", because the shared validator compared both numbers as f64. `engine_facade::exact` now does every schema number comparison (bounds, values, `enum` equality and the generation-time lower-versus-upper bound check) on exact decimals (`Decimal`: sign, digits, `i64` exponent), with no binary floating point. A number means the decimal its JSON text denotes. serde_json keeps an integer literal within 64 bits exactly and decodes anything else to binary64, which prints as its shortest round-trip decimal. A literal is *exact* when its own value equals that decoded value, and only exact literals are admitted, so every comparison uses the literal's own value. A literal that does not read back as itself (`9007199254740993.0`, `0.1000000000000000000001`, `18446744073709551616`, `1e-400`, a non-shortest float spelling of a large integer such as `-9.223372036854775808e18`) is refused wherever its text is still visible. Generation refuses it anywhere in `app.facade.json`. On both hosts `route` refuses it in `tools/call` arguments with `-32602` and a `reads back as …` detail, before rmcp or the facade decodes the message. Because every admitted bound is exact, the advertised schema prints exactly the bound it enforces. In-crate proptests (`tests_exact.rs`, 20,000 cases each) check `exact`, the printed bounds, `Prop::parse` and `Prop::check` against an `i128` rational reference model, with values around 0, ±2^53±k, ±2^63±k, 2^64-1 and 2^64, decimals such as 0.1 and 0.145, plain, padded, scientific, `E`/`+`/zero-padded exponents and `-0` spellings, inclusive and exclusive bounds, and `enum`s. Routing `Decimal::of` through f64 makes all three tests fail. `parity.py` adds an integer tool with `exclusiveMaximum` 2^53+1 and `minimum` -2^63, and an `enum` tool with 2^53+1, 2^64-1 and -2^63, each called with 12 spellings at the limits. The DO now reads and discards the rest of an oversized body, so the client always receives the `Request too large` answer instead of a reset mid-send (parity sends 16 MiB).

### Number literals by parameter type (Captain ruling after round 3)

Round 3 refused every literal that did not read back as itself, so `-9.223372036854775808e18` and other JS-style spellings were denied. Now the parameter's type decides, from the literal text itself (`engine_facade::exact`):
- **`integer` parameters** take any spelling whose exact decimal value is an integer in `[-2^63, 2^64-1]`, such as `9007199254740993.0`, `1e3` and `-9.223372036854775808e18`, and compare it as an `i128`. Non-integers fail the schema (`isError`). Integers beyond 64 bits (`1e+21`, `-9.223372036854776e18`) get `-32602`.
- **`number` parameters** are binary64. They take a literal whose exact value is some binary64 (`0.5`, `-9.223372036854775808e18`, `0.1000000000000000055511151231257827021181583404541015625`), or the shortest round-trip spelling of its nearest binary64 (`0.1`, `1e-7`, `1e+21`). They compare those doubles exactly. Anything else (`0.1000000000000000000001`, `1e-400`, `9007199254740993`) gets `-32602`.

Because acceptance depends on the type, `route` no longer judges numbers. It hands the facade the client's `arguments` text verbatim: Endpoint takes it directly, and on stdio it travels inside the canonical message as `{"chiselkit.arguments": "<text>"}`, so rmcp's decoder never rounds it. `Facade::call_text` reads each argument from its own `RawValue` text. A literal of the wrong kind is `Outcome::InvalidParams`, which both hosts map to the same `-32602`. Generation canonicalizes every numeric bound and `enum` member under the same rules, read from the raw `app.facade.json` text: integers become 64-bit integers, and numbers become exact integers or binary64 (printed shortest). So the advertised schema states exactly the bound that is enforced. `tests_exact.rs` checks reads, refusal classes, canonical and advertised values, bounds and `enum`s against an `i128` reference. That reference decides binary64-exactness from the double's bits and shortest spellings from std's `{:e}`. Its spellings include the ruling's examples. Two mutants are each caught by all three tests: routing integers through f64, and admitting every number.

| Artifact | raw B | `.br` B | gzip B |
| --- | --- | --- | --- |
| `dist/facade.wasm` | 5,521,844 | 876,982 | 1,395,290 |
| `dist/worker.mjs` (no MCP SDK) | 15,804 | 4,025 | 4,565 |
| `target/release/engine-facade-cli` (macOS arm64, tokenizer linked) | 15,422,208 | – | – |

The first build had the tokenizer linked into the WASM (9,966,578 B raw, 2,344,645 B brotli, 3,405,156 B gzip, over the 3 MB free-plan Worker limit); it passed the same gate.

### Verify (David's MBP, M4 Pro, macOS arm64, rustc 1.99.0, Node 24.20.0, workerd 1.20261209.1)

| Run | Result |
| --- | --- |
| `M6_SEED=73 scripts/verify.sh --m6-only` | exit 0 |
| `M6_DEEP=1 M6_SEED=8675309 scripts/verify.sh --m6-only` | exit 0 (10 oracle stages per model) |
| `M6_DEEP=1 M6_SEED=8402455938417844 scripts/verify.sh --m6-only` (fresh) | exit 0 (tokenizer-linked WASM build) |
| `cargo test -p engine-facade` | 4/4 |

## Milestone 7

Exactly-once writes are opt-in, per retained workbook. Put a positive integer
from 1 through 9007199254740991 in `tools/call.params._meta["chiselkit.dev/requestId"]`.
Keep that ID when retrying the same operation, even if the JSON-RPC exchange
ID changes. Use a new key for a new operation. Without a key every successful
write still allocates a transaction. The mutating tools’ `inputSchema.description`
and `engine-facade-cli stdio --help` explain the wire convention.

The Durable Object looks up the receipt before sampling edit inputs. A new
write stores the original MCP `result` bytes and tx in SQLite in the same
`transactionSync` as the delta and optional digest. A hit returns those bytes
under the caller's current exchange ID. No JS message parsing, new WASM
entrypoints, or evaluator changes. On storage failure the object drops its
speculative workbook and replays the committed journal before serving again.

On stdio, `--journal` retains the receipt in the same newline-terminated
record as its delta. The host exclusively locks the file, syncs before
acknowledging, and rebuilds its receipt index on restart. Without `--journal`
the index lives only for the current process. Neither host expires keys.
Any future compaction must retain the receipt index and its original bytes.

`HOST.m7_trace=true` (Worker) or `M7_TRACE=1` (stdio) emits protocol actions
with only the logical ID and tx. The M7 gate checks these traces against the
bounded receipt model, compares raw replies after a restart and intervening
edit, races duplicate and distinct DO writes, and recovers committed SQLite
WAL prefixes. This checks local host behavior, not Cloudflare replication or
successful delivery of every response.

Local Linux verification: `scripts/verify.sh --m7-only` reported
`model=0 controls=0 candidate=0`. Both 16-observation traces conformed. Each
host returned the original 374 result bytes after an intervening edit and
restart. Concurrent duplicate DO writes produced just load tx 1 and write
tx 2; distinct writes produced txs 1–3. The M6 raw transport differential
matched on all 113 messages and all 37 journal rows.

**Verification round 1:** `transactionSync` groups the SQL writes but can
return before workerd detects a disk I/O failure. The DO now awaits
`storage.sync()` before publishing the durable head, `LoadAppend` /
`JournalAppend`, or the acknowledgement. It holds the object's concurrency
gate across apply and sync, so other requests cannot observe speculative
rows. On failure the request returns an error, not an acknowledgement; the
next open replays the last durable head. Stdio already called `sync_data()`
before `JournalAppend` and `Ack`.

The real workerd I/O-fault regression passed three consecutive times. An
M6 database without a receipts table needs no journal rewrite: the existing
schema initialization adds the table on open. After building the hosts, run
`python3 -Bu facade/worker/test/m6_upgrade.py` to verify the old journal
bytes, the first keyed receipt, an unkeyed write, and replay after restart.

**Verification round 2:** stdio formats each `M7` observation, including its
newline, before issuing one `write_all` and flushing stderr. The packet-boundary
regression observed seven complete lines in seven writes on each host. The
journal already writes a complete newline-terminated record with one
`write_all` before syncing; no change to its format or recovery behavior.

**M6 integration:** the shared Rust router carries the operation key alongside
the original argument text. On a new write the facade validates each numeric
literal against its declared parameter type; on a retry it returns the stored
result without evaluating the arguments or sampling live clock/entropy.
Rust parses the raw `HOST` text, including full-width seeds and `m7_trace`;
the Worker receives the parsed trace flag, not reconstructed JSON. No new
facade WASM entrypoint was needed.

On both hosts, `9007199254740993` was refused for a `number` parameter
without consuming the key, then persisted verbatim for an `integer` parameter
with edit seed `9223372036854775807`. Restart and retry returned identical
result bytes at tx 2. The full M6 differential matched across 154 messages
and 52 journal rows, in addition to the wide-seed restart and refusal cases.
