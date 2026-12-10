#!/bin/bash
# usage: measure.sh <label> [cargo feature args...]
set -e
label=$1; shift
cd ${WT:-~/.capy/work/wt-tiers}
export CARGO_TARGET_DIR=~/.capy/work/target-tiers
PROFILE=${PROFILE:-wasm-size}
if ! cargo build -j2 -q -p engine-wasm-tiers --target wasm32-unknown-unknown --profile $PROFILE "$@" > /tmp/build-$label.log 2>&1; then grep -E "^error" -A7 /tmp/build-$label.log | head -40; exit 1; fi
src=$CARGO_TARGET_DIR/wasm32-unknown-unknown/$PROFILE/engine_wasm_tiers.wasm
out=~/.capy/work/tiers/out/$label
cp $src $out.raw.wasm
wasm-opt -Oz --enable-bulk-memory --enable-sign-ext --enable-nontrapping-float-to-int --enable-mutable-globals --enable-reference-types --enable-multivalue $out.raw.wasm -o $out.wasm
python3 -c "import brotli,sys;d=open(sys.argv[1],'rb').read();open(sys.argv[1]+'.br','wb').write(brotli.compress(d,quality=11,lgwin=24))" $out.wasm
raw=$(stat -c%s $out.raw.wasm); w=$(stat -c%s $out.wasm); br=$(stat -c%s $out.wasm.br)
imports=$(wasm-opt --print $out.wasm 2>/dev/null | grep -c "(import " || true)
echo "$label raw=$raw opt=$w br=$br imports=$imports" | tee -a ~/.capy/work/tiers/results.txt
