# Ceiling measurement (CHIS-176)

Measurement only, never for main. Finds where ChiselKit Sheet's workbook and per-call limits really fail, on Cloudflare
staging and local workerd, at the engine on `ecb707b`.

- `build.mjs <engine.wasm> <out>`: the Worker from `sheets/worker/src` with caps raised (or `CEILING_PROD_CAPS=1` for
  today's caps) and a `diag` RPC (WASM memory, isolate id, evict session, storage sizes). `engine-main.wasm` is
  main's engine rebuilt byte-identically (sha256 7238497f...); `raise-engine.patch` gives the engine used for the
  per-call tests (500 edits, 10,000-cell read and 10,000-cell change set raised).
- `shapes.mjs`: synthetic workbooks (table, values, model, lookup, caps) generated inside the caller.
- `caller.mjs`: the keyed staging caller (Service Binding to `Sheets`, times each RPC at the caller).
- `driver.mjs`: `ladder`, `reads`, `applies`, `changes`, `dcf`, `digests`, `cliffs`, `fable`.
- `summarize.py`: per-size tables from the JSONL in `results/`.

Report: `drive://captain-chiselkit-sheet/reports/CHIS-176.md`.
