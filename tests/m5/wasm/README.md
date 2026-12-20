# M5: compare wasm with wasm

From the repository root:

```sh
python3 -B tests/m5/wasm/gate.py --oracle-only
python3 -B tests/m5/wasm/gate.py --multi-host --seed 105
```

The first command needs no candidate. Both compile a separate, locked cdylib
against `oracle/ironcalc-upstream/base` for `wasm32-unknown-unknown`. The only
upstream feature enabled is `mock_time`. The test uses the real `wasm-bindgen`
imports (including the inline timezone JS) on Node. It does not stub `Intl`,
transpile workbook formulas to JS, patch the oracle or call a native binary.
`INFO("system") == "browser"`, a named-zone `NOW()` across two clocks, error
codes, and the wasm XIRR bits are live controls. The full suite compares every
occupied/authored cell across edits, including spill children and sheets with
non-consecutive IDs. Cleared, style-only blank addresses are not authored cells.
RNG and cycles deliberately have separate candidate-side checks: upstream is
not the M5 reference for their changed semantics.

`tz-offsets.mjs` compares the numeric `NOW(zone)` bits at identical UTC
clocks (so a different UTC offset cannot pass). It checks January and July
of each year 2024–2030. The pinned Node binary's ICU 78.3
`ucal_openTimeZones` / `uenum_next` enumeration yielded 638 IDs; filtering
through that Node's `Intl.DateTimeFormat` removed `Factory`, leaving
the 637 IDs in `icu-zone-ids.txt`. On a Node pin change regenerate this
sorted inventory from its **bundled** ICU, not the system tzdata or the
candidate. `Intl.supportedValuesOf("timeZone")` alone omits links and
legacy IDs. The sweep also covers every numeric offset in signed `HH:MM`
form; spelling variants are not separate offsets.

For a long-lived upstream process after the build, send one request per line:

```sh
node tests/m5/wasm/oracle.mjs "$PWD/target/m5/oracle-js/m5_upstream_wasm.js" --jsonl
```

### Toolchain and artifacts

- Rust 1.99.0, `rustup target add wasm32-unknown-unknown`.
- `wasm-bindgen-cli` **0.2.129**, the version locked in upstream's Cargo.lock.
- Binaryen **132** (`wasm-opt`, `wasm-dis`); Node **24.22.3** (Brotli 1.2.1).
- With `--multi-host`: Bun **1.4.4**, `npm install -g workerd@1.20261209.1`.
  On Linux use the official GitHub release tarballs for wasm-bindgen/Binaryen.
  `workerd test` runs locally; it does not need a Cloudflare account or port.

`--artifacts DIR` sets an **output** directory, default `target/m5/wasm/`.
The gate invokes Cargo on the current workspace, package `engine-wasm`, cdylib
`engine_wasm.wasm`, one build per feature combination with default features
off. It forces release LTO, `opt-level=2` (`OPT_LEVEL`, the level the
production Worker build uses in `sheets/worker/build.mjs`; `test_gate.py`
fails if the two differ), one codegen unit, panic abort, named symbols, and
the `getrandom_backend="unsupported"` cfg. Binaryen then runs `-Oz` on the
named binary, as production does: the `.named.wasm` is for frame measurements;
stripping its debug section gives the actual `.wasm` used by **all** hosts,
the `.br` measurement and the other M5 gates. All five must have zero imports.
The core four may not link the ZIP/XML adapter or export its entry point.
`tier3_full,xlsx_io` must also import/recalculate/export two real XLSX
workbooks: the inputs contain deliberately stale cached values, and the
independent XML reader checks both the live formula and corrected numeric value.

### Speed-build ceilings (David Turner, 2026-12-20)

From DAV-25's speed build on, the engine compiles at `opt-level=2` instead of
`z`: 1.35–2.3 times faster on Cloudflare for about 240 KB more
(drive `plans/engine-size-and-speed.md`). David set the tier3_xlsx ceiling at
**1,100,000 B**. The four core ceilings follow the rule this gate has always
used: **ceiling = the measured size + the tier's frozen margin from the table
below, rounded up to the next 1,000 B**. Measured on Linux x86_64 at
`4dc47a7` (the speed build with its outlining fix) plus this change (CI's ARM64
builds run about 200 B larger):

| Artifact | opt-level z (main `e3ab2c5`, CI) | opt-level 2, measured | Frozen margin | Sum | Ceiling |
| --- | ---: | ---: | ---: | ---: | ---: |
| tier0_calc | 209,975 | 256,042 | 35,785 | 291,827 | **292,000** |
| tier1_table | 254,502 | 314,628 | 39,783 | 354,411 | **355,000** |
| tier2_finance | 272,094 | 334,919 | 71,697 | 406,616 | **407,000** |
| tier3_full | 448,138 | 543,797 | 47,023 | 590,820 | **591,000** |
| tier3_xlsx | 791,552 | 1,032,701 | 68,260 | 1,100,961 | **1,100,000** (David's decision) |

The same rule would give tier3_xlsx 1,101,000 B; David's 1,100,000 B stands.
The outlining fix moved every size by under 1 KB and no ceiling.
Strict monotonicity still holds. The sections below are the history of the
earlier ceilings, all at `opt-level=z`.

### Frozen ceilings at M5 (bytes, Brotli generic, quality 11, lgwin 24)

| Artifact / Cargo feature | Spike probe | Spike real batch ABI, this gate | Baseline used | Margin | Ceiling |
| --- | ---: | ---: | ---: | ---: | ---: |
| tier0_calc | 178,008 | 212,215 | 212,215 | 35,785 | 248,000 |
| tier1_table | 218,807 | 251,217 | 251,217 | 39,783 | 291,000 |
| tier2_finance | 222,454 | 255,303 | 255,303 | 71,697 | 327,000 |
| tier3_full (core) | 410,754 | 438,918 | 449,977 | 47,023 | 497,000 |
| tier3_xlsx (`tier3_full,xlsx_io`) | 586,745 | 619,740 | 619,740 | 68,260 | ~~688,000~~ ~~800,000~~ from M11 |

The first column of measurements is the B4 `eval_a1` probe at spike `850c184`.
The next is the same spike, remeasured through its `engine-wasm` batch JSON ABI
with tier features forwarded, and its XLSX parser/serializer added for the last
row. This costs +34,207/+32,410/+32,849/+28,164/+32,995 bytes respectively.
The tier3 core baseline uses the **larger** recorded measurement (449,977 B
from the spike's original real-ABI build). The margins cover M3/M5's graph,
validation and host-boundary code; tier2 reserves another ~32 kB over tier1's
margin to install the whole financial family rather than just six functions.
The XLSX allowance is separate: no parser bytes can be charged to a core
ceiling. Actual sizes must also be strictly increasing in the order shown.

### M11 tier3_xlsx ceiling (Noggin ruling, 2026-12-14)

From M11 on, the tier3_xlsx ceiling is **800,000 B**. tier3_xlsx is the module the
hosted Worker runs, and M11 adds real surface to it (docs/contracts/m11.md).
Measurements, Brotli quality 11 after `wasm-opt -Oz`, are from the M11 gatekeeper's
throwaway prototype. Features were bisected by compile-time stubs and attributed with twiggy:

| Build | tier3_xlsx .br |
| --- | ---: |
| main `2d1c16a` / m11 gate head (M10 Worker) | 672,622 |
| prototype, every M11 feature | 805,596 |
| without the full-model bitcode snapshot | 779,420 (−26,176) |
| also without describe, traceCell and verifyIntegrity | 712,296 (−67,124) |

The remaining ~40 KB over the baseline is structural ops (engine-base insert, delete
and displace, defined-name updates), the grid and formatter for change data, the
revert transition and serde_json glue. The ceiling assumes that snapshots reuse the
XLSX import/export already linked rather than adding bitcode (an estimated floor of
760–780 KB). Every other ceiling is unchanged. tier0–tier3_full do not grow from M11
unless a feature truly belongs there, and the strict monotonicity check still holds
from the new value.

M11's engine-base pins (the `#REF!` forms in the lexer and stringify, docs/contracts/m11.md §8)
are in every tier. Measured at the lock (1a11f23) and then at the pin head (afafbe1 plus pins):

| Artifact | lock .br | pinned .br | growth | ceiling |
| --- | ---: | ---: | ---: | ---: |
| tier0_calc | 209,673 | 210,250 | +577 | 248,000 |
| tier1_table | 254,084 | 254,866 | +782 | 291,000 |
| tier2_finance | 271,382 | 272,131 | +749 | 327,000 |
| tier3_full | 447,978 | 448,692 | +714 | 497,000 |
| tier3_xlsx | 672,622 | 785,823 | +113,201 (all of M11) | 800,000 |

The frame gate reads the stack-pointer decrements in **optimized** machine
functions, not a source estimate. For each tier it records the three shared
recursive frames (`evaluate_node_or_union`, `evaluate_node_in_context`,
`evaluate_cell`), the dispatch frame (`tier_dispatch` below full,
`evaluate_function` in full) and the **dispatch path**: the most shadow stack
the dispatch and the functions it calls (direct calls, a cycle outside the
recursive frames cut where it closes) hold before the recursion re-enters a
recursive frame. A function that never moves the stack pointer holds 0 B; a
recursive frame must have a prologue, and any other way of setting the stack
pointer fails the gate. The rules:

1. The three recursive frames are present and equal in every tier.
2. Tier3_full's frames, dispatch frame and dispatch path equal an
   independently rebuilt same-source control with its evaluator dispatch
   insertion removed. At `opt-level=2` `evaluate_function` keeps everything in
   locals (0 B) in both; a frame in one and not the other fails.
3. A lower tier's dispatch path is at most full's plus its own dispatch
   frame. Until the speed build the rule was "a lower tier's dispatch frame at
   most full's", which no longer holds: at `opt-level=2` full's
   `evaluate_function` calls its ~460 implementations out of line and holds
   0 B, while a lower tier's `tier_dispatch` inlines its few implementations
   and holds 320–336 B. On the whole path tier1 holds 1,344 B against full's
   1,200 B, and tier0's 320 B exceeds the largest frame full gives any of
   tier0's six implementations (240 B, `fn_if`), so no frame-against-full rule
   holds at O2. Rule 3 therefore bounds what a lower tier's dispatch calls;
   its own dispatch frame is bounded by rule 4 alone.
4. The recursion guard binds by depth in every tier: engine-base's
   `DEFAULT_MAX_DEPTH` (64) nested formulas of (recursive frames + dispatch
   path) must fit in its `DEFAULT_MAX_STACK` (256 KiB), both read from
   `crates/engine-base/src/evaluation.rs`. This is the protection the old
   dispatch rule stood for, now checked directly in each tier: a tier whose
   recursion would reach the byte bound before depth 64 fails.

After the rules pass on the real build, the gate checks that they can fail on
it: a recursive frame 16 B larger in tier0, a tier0 dispatch path 16 B over its
allowance, a missing full dispatch, a stack guard 1 B too small for the largest
tier, and each tier3_full entry 16 B off the ungated control must each be
rejected. Real rebuilds were rejected the same way (DAV-25, CHIS-211): the
ungated control at `opt-level=z` against the O2 tiers, a 256 B buffer only the
gated `evaluate_function` holds (272 B against the control's 0 B), and a 4 KiB
buffer in tier0's `tier_dispatch` (64 × 5,520 B passes the guard). `test_gate.py` repeats them on a synthetic module, with the frameless
dispatch and a nonstandard stack-pointer write.

Measured, Linux x86_64 (B; per level = recursive frames + dispatch path; the
guard allows 4,096):

| Build | union / context / cell | tier0 | tier1 | tier2 | tier3_full and xlsx | largest per level |
| --- | --- | --- | --- | --- | --- | ---: |
| opt-level z, dispatch frame / path | 432 / 48 / 208 | 256 / 1,184 | 256 / 1,488 | 272 / 1,504 | 448 / 2,016 | 2,704 |
| opt-level 2 at `240266f`, dispatch frame / path | 608 / 48 / 112 | 320 / 928 | 336 / 1,344 | 0 / 1,008 | 0 / 1,200 | 2,112 |
| opt-level 2 with the outlining fix (`4dc47a7`) | 384 / 48 / 112 | 320 / 928 | 336 / 1,344 | 0 / 1,008 | 0 / 1,200 | 1,888 |

The outlining fix (`#[cfg_attr(target_arch = "wasm32", inline(never))]` on
`handle_concatenate` and `handle_comparison`, engine-base `arithmetic.rs`, pinned
in `scripts/check-m2-evaluator.py`) stops opt-level 2 inlining them into
`evaluate_node_or_union`, whose frame drops from 608 B to 384 B (30 to 7
WebAssembly locals); it is for M9's LAMBDA stack headroom. Native builds are
unchanged.

The B4 real batch ABI measured shared frames **432, 48,
208** B, dispatch **272/528/560/2640** B. These are evidence, not magic
constants: the assertions compare the builds under test. Seeded SCCs nest
30–64 calls on a back edge; a write with 65 nested calls must fail atomically
and leave the next transaction usable. The multi-host corpus includes all
these cases, keyed draws and both static and executed dynamic loops with an
in-loop IFERROR and an out-of-loop IFERROR reader.

### Candidate ABI

Exports: `memory`, `ck_alloc(len) -> ptr`, `ck_run(ptr,len) -> byte_len`,
`ck_out_ptr() -> ptr`; the XLSX build also exports
`ck_xlsx_roundtrip(ptr,len) -> byte_len`, returning **exported XLSX bytes** at
the same output pointer. JSON input is UTF-8 `{batches:[{ops,clock_ms,seed}]}`.
Each call starts a fresh workbook. JSON output is
`{sheets:[[id,name],...],diffs:[{Ok:MutationDiff}|{Err:...},...],cells:[{sheet_id,row,col,value},...]}`.
Use the established M2 cell encoding (`["number","<16 lowercase hex digits>"]`
for exact `f64` bits). The common JS runner has no host-specific APIs.
No host may catch a wasm trap and treat it as a successful comparison.
