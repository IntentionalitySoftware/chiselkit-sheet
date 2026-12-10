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
| `src/chisel.rs` (new) | Static precedents of a formula from its AST (`chisel_formula_deps`) and its AST as a plain `Expr` tree (`expr_of`, for `engine-core`'s policy); the runtime record of what each formula read when it last ran (formulas, anchors, spill cells, and the areas INDIRECT/OFFSET/`:` resolved: `note_read`, `note_range`, `note_reference`, `chisel_take_reads`, `chisel_forget_reads`); the partial pass `chisel_partial_pass` (upstream's pass structure over a frontier, with the run state of formulas and anchors outside it emulated by `chisel_read_outside` / `assume_state`); spill snapshot/restore and anchor-order sync; `chisel_append_sheet` (insert without evaluating, returning the formulas whose parse changed); keyed RAND/RANDBETWEEN/RANDARRAY with authored call sites kept across upstream's clones of a LAMBDA body (`note_lambda`/`enter_lambda`/`leave_lambda`) and of call arguments (`enter_copy`, `COPIES`); `chisel_formulas_run`. | Logic stays out of upstream files. Needs crate-private access (`Function`, `Evaluation`, `fetch_cell`), so it cannot live in `engine-core`. |
| *every hook below* | One out-of-line (`#[inline(never)]`) call taking references or plain integers, at most six register arguments, returning nothing or a flag, adding no local and holding no guard. Verified per function: the fork's debug stack frames on the evaluation recursion equal the pinned crate's (`objdump` prologues, 11,570 functions compared; only `Evaluation::default`, `Model::new_empty` and the leaf `random()` differ, none on the recursion). | `evaluate()` unwinds a deep recursion after a fixed number of **bytes** of stack (`max_stack`), so in a debug build (the gate's profile) the frame sizes decide where a cycle is entered and which cells get `#CIRC!`. Hooks that grew those frames by 16–160 bytes moved those marks on multi-sheet cycle walks (CHIS-10). |
| `src/evaluation.rs` | `Evaluation` gains a `chisel: Hooks` field (struct + `Default`). | State for the hooks (not on the recursion: `Evaluation` lives in `Model`). |
| `src/evaluation.rs` | `evaluate()` starts with `chisel::begin_pass()`. | Clears the per-pass site tables. |
| `src/evaluation.rs` | `evaluate_formula_cell`: a formula outside the partial pass's frontier (`read_outside`) returns its stored value (`chisel_stored_value`, a by-reference wrapper of `stored_value`). `evaluate_spill_cell`: `assume_state` gives an anchor outside the frontier the state `evaluate()` would have given it by now. | The only change to evaluation semantics, active only while `chisel_partial_pass` runs (frontier is `None` otherwise). |
| `src/evaluation.rs` | `evaluate_formula_cell`, `Evaluating` arm: while the partial pass runs formulas in dependency order (`speculation_fails`), meeting a cycle abandons the pass with `Restart::StaleCells` instead of marking it. | The pass then reruns those formulas in natural order, where upstream would enter the cycle. Never true outside a partial pass. |
| `src/evaluation.rs` | `evaluate_cell` (after the `Found` lookup): `note_lookup` for a formula or spill cell read. | Records the formulas and anchors each formula actually read. |
| `src/evaluation.rs` | `run_top`: `begin_run(key)` immediately before `compute_formula`. | The `cells_evaluated` counter sits where a parsed formula executes. |
| `src/model.rs` | `get_range`: `note_range` when a reference expression resolves to an area. | The area a `:`-built range read this time; a dependency edge until the formula runs again. |
| `src/model.rs` | `evaluate_node_or_union`, `LambdaDefKind`: `lambda_defined` before the body is stored. | Remembers the authored call sites of RAND-family calls in the body. |
| `src/model.rs` | `spill_dynamic_array`: `note_wanted` records the `(width, height)` an anchor tries to spill over. | The area a blocked or self-circular anchor wanted is not stored anywhere else. |
| `src/new_empty.rs` | `reset_parsed_structures` skips `evaluate()` when `defer_evaluation` is set. | Only `chisel_append_sheet` sets the flag; a full-pass batch uses upstream's `insert_sheet`, which evaluates as the oracle does. |
| `src/functions/logical/lambda.rs` | Both call paths: `note_lambda` when the body is fetched (`drop_lambda` on an argument-count error), `enter_lambda` / `leave_lambda` around evaluating the patched body. | Maps the random sites of the cloned body back to their authored sites. |
| `src/functions/logical/let.rs` | `fn_let`: `enter_copy_all` of the cloned arguments. | `LET(x,RAND(),x)` runs a clone of RAND; it keeps authored site 0 (CHIS-10 `authored-rand-site-in-let`). |
| `src/functions/statistical/{beta,binom,hypegeom,log_normal,normal}.rs`, `if_ifs.rs` (COUNTIF, AVERAGEIF both forms, SUMIF single criterion), `financial/mod.rs` (ACCRINTM → YEARFRAC) | `enter_copy` / `enter_copy_all` / `enter_copy_of` of the argument nodes copied into the delegated call. | Same as LET: every upstream site that clones argument nodes before evaluating them. YEARFRAC basis 4 (DAYS360 on a temporary copy) is not hooked, to keep its frame; a random call there takes the formula's only site of its family, if it has one. |
| `src/functions/lookup_and_reference/mod.rs` | `fn_indirect`: `note_reference` of the parsed reference; `fn_offset`: `note_range` of the result area. | The area INDIRECT/OFFSET resolved to, a dependency edge until the formula runs again. |
| `src/functions/mod.rs` | `evaluate_function`: the `Rand` arm calls `chisel::rand` (a leaf). | Keys RAND by its node. |
| `src/functions/math_and_trigonometry/random.rs` | `random()` draws from the keyed site being drawn, if any; RANDBETWEEN and RANDARRAY call `arm_site` after evaluating their arguments, right before drawing. | Keeps upstream's code; the first draw of a site is the contract's SplitMix value. |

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

How a batch runs (`crates/engine-core/src/lib.rs`, `policy.rs`, `graph.rs`), after the correctness-first revision of the contract:

1. The whole batch is validated first (seed range, sheet IDs, names, coordinates); an invalid batch changes nothing.
2. Before anything changes, `policy.rs` decides from the committed state (inputs, values, spill owners) and the batch's operations alone, as the contract's referee does: it builds the old and the projected static graphs (every named cell and range in every argument, also inactive `IF` arms; constant `INDIRECT`/`OFFSET` targets; the cells `SUMIFS`/`COUNTIFS`/`AVERAGEIFS`/`SUMIF`/`COUNTIF`/`AVERAGEIF` read beside a criteria range; the areas computed references last resolved to), projects every dynamic array's attempted rectangle from its shape expression (also at each `add_sheet`), and walks the affected cells from the seeds (sets, clock/seed sites whose input changed, formulas reading the sheet list or `INFO("numfile")` or an `INDIRECT` of computed text on an append, formulas whose parse changed with the append, anchors whose projected or committed area is written, pending spill interactions) toward their users. It returns a reason, `cycle` (an affected cell is on a cyclic SCC of either graph or held `#CIRC!`), `spill_shape_change` or `spill_overlap`, only when that condition holds; otherwise the affected formulas.
3. With a reason, the batch is applied as the oracle applies it (`insert_sheet` per append, which evaluates, then `set_user_input`) and upstream `Model::evaluate()` runs: `full_recalc_fallback: true` with that reason. The values are upstream's by construction.
4. Without one, sets go through `Model::set_user_input`, sheets are appended without evaluation (`chisel_append_sheet`), and `Model::chisel_partial_pass` runs exactly the affected formulas (plus any left unsettled by an earlier pass, and the formulas whose upstream parse changed with an append, with everything that reads them) with upstream's pass structure: anchors first in the anchor order with upstream's restart loop, then the others in dependency order; formulas on or downstream of a cycle run in natural order, and a cycle met in dependency order anyway reruns the pass in natural order. Formulas and anchors outside the pass keep their stored values and the run state `evaluate()` would have given them.
5. The diff compares values captured before the batch with values after, over written cells, run cells and spill areas.

As a safety net, if a partial pass ever changes a footprint the policy did not predict, the pass is undone and `evaluate()` runs with reason `spill_shape_change`; the referee would reject that reason unless the condition held, so a misprediction fails loudly instead of leaving wrong values. Measured with an instrumented build: it never fired on the gate (`M2_SEED=146606 M2_CASES=64`); on 12,000 wide-fuzzer histories (seeds 7001, 7003, 7005, ~47,000 batches) it fired 29 times; the only value mismatch in those runs is the open contract gap below.

`cells_evaluated` is the difference of `Model::chisel_formulas_run()` across the batch; the counter is incremented in `evaluation.rs::run_top` right before `compute_formula`, including the partial pass(es) and any fallback `evaluate()`.

Incrementality on the gate's large books (re-measured at `fix(m2): pass correctness-first contract`, `M2_SEED=146606`, identical to `feat(m2): complete milestone 2`; per batch: gate cone / `cells_evaluated` / wrapped libm `sin` calls). The full-recalc fallback fires on **0** of their batches, and on 0 batches of the twelve small acyclic `dag-small-*` books, where `cells_evaluated` equals the cone on every batch:

| History | Batches |
| --- | --- |
| `dag-large-diamonds` (10,010 formulas) | 10010/10010, 10/10, 9/9, 6/6, 20/20, 18/18, 10/10, 6/6 |
| `dag-large-ladder` (10,010 formulas) | 10010/10010, 10/10, 10/10, 0/0, 21/21, 19/19, 10/10, 10/10 |
| `physical-recalc-probe` (10,000 `SIN`) | 10000/10000/10000 sin, 1/1/1, 2/2/2, 0/0/0 |

(The `physical-recalc-probe` row is from M2 completion; at this commit it is enforced by the gate's physical work limit, which passes.)

Each large history replays in about 1.4 s (debug build). Extra probes outside the gate: a 300-cell reverse chain evaluates exactly its cone (299, 299, 150); a 100-cell cycle evaluates exactly 100; on the 10,000-`SIN` book an `add_sheet`-only batch and an empty batch with a new clock and seed evaluate 0 formulas and call `sin` 0 times.

Verify runtimes (4 vCPU cloud machine, rustc 1.99.0, warm `target/`):

| Run | Result | Wall |
| --- | --- | --- |
| `M2_CASES=12 M2_SEED=146606 PROPTEST_CASES=512 PROPTEST_RNG_SEED=146606 scripts/verify.sh` (CI size) | exit 0, 88 M2 histories | 140 s |
| `M2_CASES=256 M2_SEED=146606 PROPTEST_CASES=4096 PROPTEST_RNG_SEED=146606 scripts/verify.sh` | exit 0, 576 M2 histories | 225 s |
| `tests/m2/gate.py`, `M2_CASES=256`, seeds 718913, 718921, 718927, 942071, 942073, 942079 (CHIS-10) and fresh 31337, 271828, 8675309 | exit 0 each | 142–172 s each |
| `tests/m2/gate.py`, `M2_CASES=12`, CI seeds 433994095925108258, 3136919394231621152, 515069246004310452 | exit 0 each | 53–58 s each |

The upstream suite also passes on the fork with the hooks compiled in: `cargo test -p engine-base --features chiselkit` gives 3141 passed, 8 ignored, 26 doctests.

Known limits:

- A formula whose last run read nothing on record (written in this batch, or never run) is ordered by its static precedents; a dynamic reference it resolves for the first time is learned on that run.
- M2 cannot create defined or table names, and an unknown function is an error: none of these add a precedent. Their arguments are ordinary precedents, so `IFERROR(Uninstalled(B1),B1)` reruns only when B1 changes.
- A batch whose affected cells touch a cyclic component of either static graph, or a cell that held `#CIRC!`, is a disclosed full pass (`cycle`), as the contract allows: exact `#CIRC!` placement depends on where `evaluate()` enters the cycle. Edits that reach no cycle stay within their cone on such books (the gatekeeper's `unchanged-upstream-cycle-outside-cone` ruling).
- A strongly connected component larger than the evaluation depth limit (64) recurses through upstream's unwind/replay, which may run some formulas twice; the counter reports those runs.
- **Open contract gap (reported to the Captain):** upstream `evaluate()` runs dynamic-array anchors before the natural order, so a new or changed anchor enters a cycle first through whichever arm it takes, also one behind an unknown `IF` condition. The contract counts only *selected* entry edges, so it allows neither `cycle` nor more than cone+2 work, yet the oracle's `#CIRC!` marks move. Smallest repro, in the fixture language: batch 1 `C1` `=D4`, `D4` `=D1+C3`, `C3` `=ISERROR(D1)`; batch 2 `D1` `=C1`; batch 3 `A2` `=IF(A4>0,SEQUENCE(2),C3)` (also `=LET(y,0,IF(A4>0,A4,C3))`). The oracle turns A2 and C3 to `#CIRC!`; the engine, following the contract's affected set, runs A2 alone and leaves C3 `TRUE`.
- `M1` writes (`set_user_input`/`add_sheet`/`evaluate`) keep the graph current, but interleaving them with M2 replay is not defined by the contract.
