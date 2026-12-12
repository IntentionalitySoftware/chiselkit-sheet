# M5 cycle and entropy referee

```
python3 -B tests/m5/cycles/run.py --oracle-only --seed 73
python3 -B tests/m5/cycles/run.py --seed 73
python3 -B tests/m5/cycles/run.py --deep --seed 2863381339
```

The first phase does **not** build or consult engine-core. M3’s stock IronCalc binary supplies authored formula identity and parse status. `tests/m3/static_graph.py` and `integrity._components` derive static SCCs for the generated grammar; the real CHIS-33 hand-drawn fixtures supply SCCs for syntax outside that grammar (including whole rows/columns, intersections, spill, names). **No static guard pruning**: a dormant direct self-mention pins the formula. The independent, restricted scalar/reference walker in `rules.py` follows only executed reads in the dynamic fixtures. A re-entrant read pins the suffix of the active path beginning with the read cell, even when an actual loop member uses IFERROR. Resolving a reference as metadata is not a value read. These dynamic members do not create M3 integrity findings.

In a **cut copy** each member reads an isolated single-cell self-cycle. The stock oracle evaluates the copy. This yields ordinary downstream errors, catches, numeric results and spills without asking upstream to decide membership. The original workbook, never the cut copy, goes to every compatible candidate. Native adapters also call the real `verify_integrity()` on it and compare the complete set of cycle reports. Workbook-scoped named fixtures use existing native `with_schema`; the wasm edit ABI has no define-name operation.

For keyed entropy the cut copy uses independently calculated draws as operands; stock IronCalc still computes the dependency chain, spill and arithmetic. For the 1-based successful transaction number and actual draw number `k`, use unsigned wrapping 64-bit arithmetic and the SplitMix64 finalizer `H` (xor-right-30/multiply, xor-right-27/multiply, xor-right-31). Starting at `s=seed`, fold `tx, sheet_id, row, col` in that order via `s=H(s+0x9e3779b97f4a7c15+field)`. Draw `k` is the high 53 bits of `H(s+k*0x9e3779b97f4a7c15)` times `2^-53`. Reset the draw index on each fresh evaluation of that cell; skipped branches consume no draws, and nested formula cells use their own counters. At `(seed=0,tx=1,sheet_id=1,row=1,col=1)`, the first two doubles have bits `3fc7acbcbcb2fa8c`, `3fe9b7827562dca0`. The corpus checks insertion of a volatile sibling, replayed deep RAND chains, nonsequential sheet IDs, repeated/changed seeds, RANDBETWEEN and row-major RANDARRAY.

**Nesting** counts syntactic depth per formula (atoms zero, nested calls/groups/unary/binary operators +1), not total argument count, parentheses in quoted text, or workbook dependency depth. Accept 64; at 65 reject the *batch* with `FormulaNestingExceeded`, leaving previous cells and the transaction counter unchanged.

The replayable Rust proptest drives the same graph shapes in both phases. Every shape has four installed-family variants (IF/SUM, IFERROR, LET/NPV, ISERROR). On failure it shrinks the graph and re-runs the referee on every new shrink before consulting any candidate. All native debug and release full-tier results and all applicable wasm tier results must match the independent expected tagged values, including binary64 bits. `--deep` raises 64 graphs to 512. This property is separate from the 50,000 tier-refinement cases.

The fixed histories distinguish two kinds of read: reading a formula already pinned to an error, and re-entering a still-active unpinned formula. Some histories therefore have an explicitly different reverse-order witness. Only ascending stable `(sheet_id,row,col)` order decides the answer, even when the sheets were added in descending ID order.

`workbooks.py` checks a copy-down `RAND()+B(next)` calculation against the stock sum of independently keyed draws at every row (32 and 128 rows). Its journal history merges and splits two static cycles, retargets an executed cycle, and resizes, pins and restores a `RANDARRAY` anchor. A rejected provisional sheet and edits must not alter the spill or the next draw. The native SQLite check closes and reopens the journal at each prefix and compares the live and restored values, original inputs, sheet catalogue, successful deltas and both diff address/value lists to independent expectations. Extra unauthored, materialized blanks are permitted by the M2 contract.

`depth_sweep.py` bypasses the facade's fixed recursion policy, not the
evaluator. It sets the public depth and stack-byte limits on fresh full-tier
models and repeats each run on 4 and 16 MiB threads in debug and release.
Two dynamic loops distinguish an outside catcher from an unfinished
continuation that must still read an active ancestor. A 16-cell chain draws
on both sides of each dependency. Every budget is graded against the
independent membership/ordinal rules and pristine cut-workbook values, not
against another candidate run.
