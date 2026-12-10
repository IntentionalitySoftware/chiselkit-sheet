# M2 single-edit latency

`scripts/m2-bench` measures `engine_core::Workbook::apply_batch` in native
Rust and in the same Rust crate compiled to WebAssembly and executed by
Node. Run it on the engine revision being reported; these are measurements,
not a pass/fail budget. `scripts/verify.sh` does not run this benchmark.

## Run

From the checkout, with Bash, Python 3, Rust/Cargo and Node 24 on `PATH`:

```sh
rustup target add wasm32-unknown-unknown
cargo install --locked --version 0.2.130 wasm-bindgen-cli
scripts/m2-bench
```

An official `wasm-bindgen` release binary of the same version works in place
of `cargo install`. The CLI and Rust `wasm-bindgen` crate must match.
Both builds use Cargo's default `--release` profile in the isolated
`crates/diff-harness/m2/bench` workspace. Build artifacts default to
`target/m2-bench`; set `CARGO_TARGET_DIR` to override. The script prints the
Rust, Node and binding-generator versions followed by one latency line per
target and workbook. Record those lines, the engine commit and machine in
`STATUS.md` when reporting a build.

## What one sample measures

The runner takes the first committed batch from each of the M2 graph
generator's `dag-large-diamonds` and `dag-large-ladder` histories, seed 42.
Each book has 1,001 rows of ten formulas split across three sheets: overlapping
range/diamond dependencies on one, ten-hop chains on the other. Both runtimes
consume the same generated JSON. One initial batch loads the book; then 10
warm-up edits and 100 measured edits are committed on that same book. Each
changes just one input in column A of Sheet1. Zero-based edit `i` sets row
`1 + (97*i mod 1001)` to `1000+i`, a different literal from the fixture's
original 1–24. The clock (1700000000000 ms) and seed (42) stay fixed.

The clock starts after constructing the one-edit batch and stops when
`apply_batch` returns, so the measurement includes recalculation and
construction of the mutation diff and row delta. It excludes startup,
fixture generation, JSON decoding, warm-up, checking/dropping the result,
SQLite and serialization. The harness checks that each edit changed an input
and moved dependent values. Latencies are wall-clock milliseconds, using
`Instant` natively and Node's monotonic `performance.now()` from WASM. The
p50 and p95 use nearest rank (the 50th and 95th sorted observations).

## Node host surface

The WASM path uses `wasm-bindgen --target web` to retain the engine's inline
ES module for timezone validation. The Node runner imports the generated
module and calls `initSync` with bytes read from disk; it does not fetch a URL
or launch a browser. Node supplies `Intl.DateTimeFormat` (including UTC) and
`performance.now()` directly. No `window`, DOM, fake timezone, or browser
polyfills are installed. This measures the engine API, not a public JS ABI:
JSON crosses the JS/WASM boundary only to initialize the book, and the
per-edit timer runs inside the benchmark wrapper.
