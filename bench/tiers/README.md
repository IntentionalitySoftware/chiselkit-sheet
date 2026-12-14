# Tier perf study harness (CHIS-98, bench-tiers only)

Measurement code for the per-workbook engine tier study. Nothing here ships.

- `crates/engine-wasm` gains a `sessions` feature: the session ABI without `.xlsx`
  import/export (XLSX open answers InvalidXlsx, export ExportFailed), so tiers 0-3_full
  can run as the M10 Sheets Worker. `xlsx_io` now implies it; engine-core's
  `workbook_sessions` no longer forces tier3_full.
- `sheets/worker` gains bench-only probes (`Sheets.bench`, `WorkbookObject.bench`:
  stats, abort, dump, load) and `BENCH_FEATURES` / `BENCH_DIST` in build.mjs.
- `gen.py` writes the workbooks, `cf.py` deploys `chiselkit-staging-tier-*`, `caller.mjs`
  is the key-gated staging caller (service bindings), `setup.py` / `cold.py` / `evict.py` /
  `upgrade.py` drive Cloudflare, `local.mjs` / `local_sweep.sh` / `local_wd.py` are the
  Node and workerd cross-checks, `analyze.py` summarizes.

Report: reports/CHIS-98.md in the Noggin drive.
