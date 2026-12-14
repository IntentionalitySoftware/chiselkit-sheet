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
off. It forces release LTO, `opt-level=z`, one codegen unit, panic abort,
named symbols, and the `getrandom_backend="unsupported"` cfg. Binaryen then
runs `-Oz` on the named binary: the `.named.wasm` is for frame measurements;
stripping its debug section gives the actual `.wasm` used by **all** hosts,
the `.br` measurement and the other M5 gates. All five must have zero imports.
The core four may not link the ZIP/XML adapter or export its entry point.
`tier3_full,xlsx_io` must also import/recalculate/export two real XLSX
workbooks: the inputs contain deliberately stale cached values, and the
independent XML reader checks both the live formula and corrected numeric value.

### Frozen ceilings (bytes, Brotli generic, quality 11, lgwin 24)

| Artifact / Cargo feature | Spike probe | Spike real batch ABI, this gate | Baseline used | Margin | Ceiling |
| --- | ---: | ---: | ---: | ---: | ---: |
| tier0_calc | 178,008 | 212,215 | 212,215 | 35,785 | **248,000** |
| tier1_table | 218,807 | 251,217 | 251,217 | 39,783 | **291,000** |
| tier2_finance | 222,454 | 255,303 | 255,303 | 71,697 | **327,000** |
| tier3_full (core) | 410,754 | 438,918 | 449,977 | 47,023 | **497,000** |
| tier3_xlsx (`tier3_full,xlsx_io`) | 586,745 | 619,740 | 619,740 | 68,260 | ~~688,000~~ **800,000** from M11 |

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
functions, not a source estimate. The three shared recursive frames
(`evaluate_node_or_union`, `evaluate_node_in_context`, `evaluate_cell`) must
be present and equal at every tier. `tier_dispatch` below full (or the
`evaluate_function` implementation if retained) can be smaller but not larger
than full dispatch. Tier3 must also match an independently rebuilt same-source
control with its evaluator dispatch insertion removed, including
`evaluate_function`. The B4 real batch ABI measured shared frames **432, 48,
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
