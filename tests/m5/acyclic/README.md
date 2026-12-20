# M5-EVAL-1 acyclic differential

```sh
python3 -B tests/m5/acyclic/run.py --seed 68337 --oracle-only
python3 -B tests/m5/acyclic/run.py --seed 68337
```

Both commands require the M5 CI toolchain, including Bun and workerd. The
first uses only gatekeeper code and the SHA-locked upstream engine; the second
adds `tier3_full` candidates. Neither reads expected results from a cache.
For each Cargo profile (debug and release), native upstream and candidate
run the same edit prefixes. Node, Bun and workerd each run their **own**
same-profile upstream wasm-bindgen module **and** candidate wasm module.
Release uses the M5 candidate: `opt-level=2`, as production, then `wasm-opt -Oz`. No host gets another host's answer.

The DAGs comprise six seeded 140-link forward chains with shared precedents,
a three-sheet spill/lookup diamond with descending or ascending stable IDs,
and a 36-payment amortization schedule. Edits change leaves, intermediate
formulas, spill shapes, and selected branches. A literal `#CIRC!` tests an
ordinary error and its outside catcher without introducing a cycle. XIRR is
a target-sensitive numeric control (one ULP separates Linux and wasm).
There are no volatile draws, clock reads or actual cycles.

The comparison covers the sheet catalog and every populated cell (including
spill children) at every transaction prefix. Numbers remain exact binary64
hex strings and error, text and boolean tags are preserved. Only unauthored,
materialized blanks are ignored, as in the M2 contract. The scoreboard's
negative controls drop a cell, insert an extra cell, or flip one numeric ULP.
