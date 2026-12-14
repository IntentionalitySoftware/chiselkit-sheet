#!/usr/bin/env bash
# Local Node sweep: fresh process per sample. Output: JSON lines.
cd ~/.capy/work
out=${1:-results/local.jsonl}; mkdir -p results; : > "$out"
for rep in 1 2 3 4 5 6 7 8; do
  for t in tier0_calc tier1_table tier2_finance tier3_full tier3_xlsx; do
    for w in small table dcf dcfx; do
      [ $w = dcfx ] && [ $t != tier3_xlsx ] && continue
      n=200; case $w in dcf|dcfx) n=300;; esac
      r=$(node --expose-gc bench/bench/tiers/local.mjs dist/$t books $w $n 2>&1 | tail -1)
      echo "{\"tier\":\"$t\",\"rep\":$rep,\"mode\":\"lazy\",\"r\":$r}" >> "$out"
      r=$(node --expose-gc --no-wasm-lazy-compilation bench/bench/tiers/local.mjs dist/$t books small 1 2>&1 | tail -1)
      [ $w = small ] && echo "{\"tier\":\"$t\",\"rep\":$rep,\"mode\":\"eager\",\"r\":$r}" >> "$out"
    done
  done
done
echo done
