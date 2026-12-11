#!/usr/bin/env bash
# The CI image is x86_64 Linux. These are the tools behind the recorded sizes.
set -euo pipefail
dir=${1:?usage: install-m5-wasm-tools.sh EMPTY_DIRECTORY}
mkdir -p "$dir"
cd "$dir"
curl -fsSL --retry 3 -o binaryen.tgz https://github.com/WebAssembly/binaryen/releases/download/version_132/binaryen-version_132-x86_64-linux.tar.gz
curl -fsSL --retry 3 -o bindgen.tgz https://github.com/wasm-bindgen/wasm-bindgen/releases/download/0.2.129/wasm-bindgen-0.2.129-x86_64-unknown-linux-musl.tar.gz
sha256sum -c <<'HASHES'
195ddc94f9bc89f45abdabb0b9eea86023d727ba90eac8b35b80f2544fc30572  binaryen.tgz
82d12bb940e2d4e72e0d5605387fc1b8ca179044e012b620f0ce4e7440e8320e  bindgen.tgz
HASHES
tar xf binaryen.tgz
tar xf bindgen.tgz
mkdir -p bin
for tool in wasm-opt wasm-dis; do ln -sf "$PWD/binaryen-version_132/bin/$tool" "bin/$tool"; done
ln -sf "$PWD/wasm-bindgen-0.2.129-x86_64-unknown-linux-musl/wasm-bindgen" bin/wasm-bindgen
npm install --no-audit --no-fund --prefix "$PWD" workerd@1.20261209.1
ln -sf "$PWD/node_modules/.bin/workerd" bin/workerd
echo "Add $PWD/bin to PATH for the M5 gate."
