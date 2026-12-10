#!/usr/bin/env bash
# Builds the facade WASM (wasm-bindgen 0.2.130, --target web) into $1 (default ~/.capy/work/m6/pkg).
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-$HOME/.capy/work/m6/pkg}"
cargo build -p engine-facade-wasm --release --target wasm32-unknown-unknown
wasm-bindgen --target web --out-dir "$out" target/wasm32-unknown-unknown/release/engine_facade_wasm.wasm
ls -l "$out"
