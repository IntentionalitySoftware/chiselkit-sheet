# Status

## Upstream provenance

- Upstream: https://github.com/ironcalc/IronCalc, pinned commit `4a720464316d49ab6f00dd0365c59e8f79db8cf5` (`oracle/PINNED`).
- `crates/engine-base` is a copy of every file in `oracle/ironcalc-upstream/base` (563 files): `Cargo.toml`, `build.rs`, `.gitignore`, `README.md`, `LICENSE-MIT`, `LICENSE-Apache-2.0`, `THIRD-PARTY-NOTICES.md`, `examples/` and `src/` (including `src/test/`, `src/language/language.bin` and `src/locale/locales.bin`). Licenses and notices are kept unchanged.
- Neither `engine-base` nor `engine-core` depends on anything under `oracle/`.

## Patches to engine-base versus the oracle

Verify with `diff -r oracle/ironcalc-upstream/base crates/engine-base`.

| File | Change | Why |
| --- | --- | --- |
| `Cargo.toml` | Package `name` is `engine-base` instead of `ironcalc_base`. | Cargo rejects two path packages with the same name and version in one graph (the harness links the oracle and the engine together). |
| `Cargo.toml` | Adds `[lib] name = "ironcalc_base"`. | Keeps the library crate name, so `src/`, `examples/`, unit tests and doctests compile byte-for-byte unchanged and upstream merges stay clean. `engine-core` imports it under the dependency key `engine_base`. |
| `Cargo.toml` | Adds the `chiselkit` feature (off by default). | Every source patch below is `#[cfg(feature = "chiselkit")]`; without the feature the fork compiles to upstream's code. `engine-core` enables it with `mock_time`. |
| `src/lib.rs` | `#[cfg(feature = "chiselkit")] pub mod chisel;` | New file `src/chisel.rs` holds all hook logic, so upstream merges touch only the one-line hooks below. |
| `src/chisel.rs` (new) | Static precedents of a formula from its AST (`chisel_formula_deps`); the runtime record of what each formula read when it last ran (formulas, anchors, spill cells, and the areas INDIRECT/OFFSET/`:` resolved: `note_read`, `note_range`, `chisel_take_reads`, `chisel_forget_reads`); the partial pass `chisel_partial_pass` (upstream's pass structure over a frontier: anchors in anchor order, then non-anchors in dependency order with a natural-order retry, upstream's restart loop, and the run state of anchors outside the frontier emulated by `chisel_read_outside`); spill snapshot/restore and anchor-order sync for the fallback; `chisel_append_sheet` (insert without evaluating, returning the formulas whose parse changed); keyed RAND/RANDBETWEEN/RANDARRAY, with the authored call sites of a LAMBDA body kept across upstream's clone of the body; `chisel_formulas_run`. | Logic stays out of upstream files. Needs crate-private access (`Function`, `Evaluation`, `fetch_cell`), so it cannot live in `engine-core`. |
| `src/evaluation.rs` | `Evaluation` gains a `chisel: Hooks` field (struct + `Default`). | State for the hooks. |
| `src/evaluation.rs` | `evaluate_formula_cell`: a formula outside the partial pass's frontier calls `chisel_read_outside` and returns its stored value. `evaluate_spill_cell`: an anchor outside the frontier counts as `Evaluated`. | The only change to evaluation semantics, active only while `chisel_partial_pass` runs (frontier is `None` otherwise). `chisel_read_outside` replays the reads of that formula's last run so that restarts and anchor turns happen where `evaluate()` would have them. |
| `src/evaluation.rs` | `evaluate_formula_cell`, `Evaluating` arm: while the partial pass runs formulas in dependency order (`speculating`), meeting a cycle abandons the pass with `Restart::StaleCells` instead of marking it. | A cycle's `#CIRC!` marks depend on where the recursion enters it; the pass then reruns those formulas in natural order, where upstream would enter it. Never true outside a partial pass. |
| `src/evaluation.rs` | `evaluate_cell` (after the `Found` lookup): `note_read` for a formula or spill cell read. | Records the formulas and anchors each formula actually read: the dynamic edges of INDIRECT/OFFSET/`:` readers and the read order the partial pass replays. |
| `src/evaluation.rs` | `run_top`: `chisel.begin_run(key)` (`formulas_run += 1`, and a fresh read record for the cell) immediately before `compute_formula`. | The `cells_evaluated` counter sits where a parsed formula executes: repeats after an unwind or restart count, cells marked `#CIRC!` without running do not, full `evaluate()` counts too. |
| `src/model.rs` | `get_range`: `note_range` when a reference expression resolves to an area. | The area an INDIRECT, OFFSET or `:`-built range read this time; it is a dependency edge until the formula runs again. |
| `src/model.rs` | `evaluate_node_or_union`, `LambdaDefKind`: `lambda_defined` before the body is stored. | Remembers the authored call sites of RAND-family calls in the body; upstream clones the body for every call, so node identity there is not the authored site. |
| `src/functions/logical/lambda.rs` | Both call paths: `lambda_id` of the callee, then `enter_lambda` around evaluating the patched body. | Maps the random sites of the cloned body back to their authored sites. |
| `src/model.rs` | `spill_dynamic_array` records the `(width, height)` an anchor tries to spill over. | The area a blocked (`#SPILL!`) or self-circular anchor wanted is not stored anywhere else; `engine-core` needs it to know which edits can unblock it. |
| `src/new_empty.rs` | `reset_parsed_structures` skips `evaluate()` when `defer_evaluation` is set. | Upstream `insert_sheet` evaluates the whole workbook; a sheet append alone must not. Only `chisel_append_sheet` sets the flag. |
| `src/functions/mod.rs` | `evaluate_function` first offers RAND/RANDBETWEEN/RANDARRAY to `chisel::host_function`. | With a host seed, runs the function inside a keyed call site (seed, sheet ID, row, column, site ordinal found by node identity in the cell's AST). Returns `None` (no effect) for other functions or without a seed. |
| `src/functions/math_and_trigonometry/random.rs` | `random()` (both native and wasm variants) draws from the innermost keyed site if one is active. | Keeps upstream's RAND/RANDBETWEEN/RANDARRAY code unchanged; the first draw of a site is the contract's SplitMix value. |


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

Done at the `feat(m2): complete milestone 2` commit. `engine-core` implements `docs/contracts/m2.md`: `apply_batch` with `Edit`, `MutationDiff`, `CellChange`, `RecalcStats` and `RowDelta`, and the reads `sheet_catalog`, `cell_addresses` and `cell_input`. `crates/engine-store` is the native reference SQLite adapter (`SqliteStore::{open, append, load}`) with exactly the `tx`/`op` schema; `rusqlite` (bundled) is a `cfg(not(target_arch = "wasm32"))` dependency and the crate body is `cfg`'d out on wasm.

How a batch runs (`crates/engine-core/src/lib.rs`, `graph.rs`):

1. The whole batch is validated first (seed range, sheet IDs, names, coordinates); an invalid batch changes nothing.
2. Sets go through `Model::set_user_input`; each formula's static precedents (cells, ranges, cross-sheet, `A1#`) are read from its AST and replace its old edges in the graph, and what it read when it last ran is forgotten. Sheets are appended without evaluation; formulas whose parse changed with the new sheet, or that call SHEET/SHEETS/INDIRECT, are re-read and forced dirty. If what is pending at the append reaches a dynamic anchor, it is evaluated there, as upstream's `insert_sheet` would (spill history can carry over).
3. Every formula run records what it read: formulas, anchors and spill cells, and the areas INDIRECT, OFFSET and `:`-built ranges resolved to. Resolved areas are dependency edges until the formula runs again, so an INDIRECT/OFFSET/range reader is reached only when its selector or the area it resolved changes (the Captain's ruling on the clarified contract). The cone is a BFS over reverse edges from the edited positions plus forced formulas: NOW/TODAY when `clock_ms` changed, RAND family when `seed` changed, re-read formulas after an append, and circular anchors whose area became occupied. A dynamic anchor's spill cells are its outputs; the anchor depends on every cell of the area it spills over or wanted.
4. `Model::chisel_partial_pass` runs the cone with upstream's pass structure: anchors first in the anchor order, with upstream's restart loop, and the run state of anchors outside the cone emulated from their recorded reads; then the other formulas in dependency order (iterative Tarjan over the edges they actually read last time, so an inactive branch such as `IF(FALSE,A1,0)` makes no cycle). Formulas on a predicted cycle, or downstream of one, run in natural order. If a cycle is met in dependency order anyway, the pass drops that order and reruns in natural order, so a cycle is always entered where `evaluate()` enters it. Because `#CIRC!` marks depend on that entry, the graph keeps which formulas are `#CIRC!`; when a cone formula, or one that reaches it, would now enter such a cycle earlier than before (or no longer enters it), the cycle and its readers join the cone.
5. The diff compares values captured before the batch with values after, over written cells, cone cells and spill areas.

Full-recalc fallback (`full_recalc_fallback: true`, reason `spill_shape_change`) happens only when, after the partial pass, a dynamic anchor in the cone changed its spill area or its blocked/spilled/circular state. A stale spill read with an unchanged footprint is retried inside the pass (upstream's restart), not a fallback. On fallback, the anchors' spill cells and anchor order are restored to their pre-pass state and upstream `Model::evaluate()` runs, so the result is the oracle's. The `volatile` fallback is never used: volatile formulas are recalculated incrementally.

`cells_evaluated` is the difference of `Model::chisel_formulas_run()` across the batch; the counter is incremented in `evaluation.rs::run_top` right before `compute_formula`, including the partial pass(es) and any fallback `evaluate()`.

Incrementality on the gate's large books (measured at `feat(m2): complete milestone 2`, `M2_SEED=146606`; per batch: gate cone / `cells_evaluated` / wrapped libm `sin` calls):

| History | Batches |
| --- | --- |
| `dag-large-diamonds` (10,010 formulas) | 10010/10010, 10/10, 9/9, 6/6, 20/20, 18/18, 10/10, 6/6 |
| `dag-large-ladder` (10,010 formulas) | 10010/10010, 10/10, 10/10, 0/0, 21/21, 19/19, 10/10, 10/10 |
| `physical-recalc-probe` (10,000 `SIN`) | 10000/10000/10000 sin, 1/1/1, 2/2/2, 0/0/0 |

Each large history replays in about 1.4 s (debug build). Extra probes outside the gate: a 300-cell reverse chain evaluates exactly its cone (299, 299, 150); a 100-cell cycle evaluates exactly 100; on the 10,000-`SIN` book an `add_sheet`-only batch and an empty batch with a new clock and seed evaluate 0 formulas and call `sin` 0 times.

Verify runtimes (4 vCPU cloud machine, rustc 1.99.0, warm `target/`):

| Run | Result | Wall |
| --- | --- | --- |
| `M2_CASES=256 M2_SEED=146606 PROPTEST_CASES=4096 PROPTEST_RNG_SEED=146606 scripts/verify.sh` | exit 0, 264 M2 histories | 146 s |
| `python3 -B tests/m2/gate.py` (default 12 cases) | exit 0, 20 histories | 36 s |

The upstream suite also passes on the fork with the hooks compiled in: `cargo test -p engine-base --features chiselkit` gives 3141 passed, 8 ignored, 26 doctests.

Known limits:

- A formula whose last run read nothing on record (written in this batch, or never run) is ordered by its static precedents; a dynamic reference it resolves for the first time is learned on that run.
- M2 cannot create defined or table names, and an unknown function is an error: none of these add a precedent. Their arguments are ordinary precedents, so `IFERROR(Uninstalled(B1),B1)` reruns only when B1 changes.
- Re-entering a cycle walks the formulas downstream of every `#CIRC!` formula once per batch; that cost is zero on a book without cycles.
- A strongly connected component larger than the evaluation depth limit (64) recurses through upstream's unwind/replay, which may run some formulas twice; the counter reports those runs.
- `M1` writes (`set_user_input`/`add_sheet`/`evaluate`) keep the graph current, but interleaving them with M2 replay is not defined by the contract.
