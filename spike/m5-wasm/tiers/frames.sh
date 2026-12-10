#!/bin/bash
# usage: frames.sh <label> [feature args]  -> native release + wasm (lto,z) unstripped frame sizes
cd ~/.capy/work/wt-tiers; export CARGO_TARGET_DIR=~/.capy/work/target-tiers
label=$1; shift
cargo build -j2 -q -p engine-wasm-tiers --profile native-frames "$@" > /tmp/fn-$label.log 2>&1 || { tail -20 /tmp/fn-$label.log; exit 1; }
cargo build -j2 -q -p engine-wasm-tiers --target wasm32-unknown-unknown --profile wasm-names "$@" > /tmp/fw-$label.log 2>&1 || { tail -20 /tmp/fw-$label.log; exit 1; }
cp $CARGO_TARGET_DIR/native-frames/libengine_wasm_tiers.so ~/.capy/work/tiers/out/$label.native.so
cp $CARGO_TARGET_DIR/wasm32-unknown-unknown/wasm-names/engine_wasm_tiers.wasm ~/.capy/work/tiers/out/$label.names.wasm
{ echo "## $label native x86_64 release"; python3 ~/.capy/work/tiers/frames.py native ~/.capy/work/tiers/out/$label.native.so; echo "## $label wasm32 (lto, opt z, pre wasm-opt)"; python3 ~/.capy/work/tiers/frames.py wasm ~/.capy/work/tiers/out/$label.names.wasm; } | tee -a ~/.capy/work/tiers/frames.txt
