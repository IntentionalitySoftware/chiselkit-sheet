#!/usr/bin/env bash
# Runs the cycle probe in native debug, native release, wasm32 debug and wasm32
# release, with and without the static-cycles feature, into $OUT.
set -euo pipefail
cd "$(dirname "$0")"
OUT=${OUT:-$PWD/out}
T=${CARGO_TARGET_DIR:-$PWD/target}
mkdir -p "$OUT"
for feat in off on; do
  args=(--target-dir "$T/$feat")
  [ $feat = on ] && args+=(--features static-cycles)
  cargo build -q "${args[@]}" --bin cycles-probe
  cargo build -q "${args[@]}" --release --bin cycles-probe
  "$T/$feat/debug/cycles-probe" > "$OUT/native-debug-$feat.txt"
  "$T/$feat/release/cycles-probe" > "$OUT/native-release-$feat.txt"
  for prof in debug release; do
    pa=(); [ $prof = release ] && pa=(--release)
    cargo build -q "${args[@]}" "${pa[@]}" --lib --target wasm32-unknown-unknown
    pkg="$T/$feat/pkg-$prof"
    wasm-bindgen --target web --out-dir "$pkg" "$T/$feat/wasm32-unknown-unknown/$prof/cycles_probe.wasm"
    printf '{"type":"module"}\n' > "$pkg/package.json"
    node --stack-size=${NODE_STACK:-984} node.mjs "$pkg/cycles_probe.js" > "$OUT/wasm-$prof-$feat.txt"
  done
done
cd "$OUT" && md5sum *.txt
