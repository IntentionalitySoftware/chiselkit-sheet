#!/usr/bin/env bash
set -euo pipefail
dir=${1:?usage: install-m5-wasm-tools.sh EMPTY_DIRECTORY}
arch=$(uname -m)
case "$(uname -s)/$arch" in
  Linux/x86_64)
    binaryen_sha=195ddc94f9bc89f45abdabb0b9eea86023d727ba90eac8b35b80f2544fc30572
    bindgen_sha=82d12bb940e2d4e72e0d5605387fc1b8ca179044e012b620f0ce4e7440e8320e
    ;;
  Linux/aarch64)
    binaryen_sha=c58562417836c5d0493d89bdefc434933bdc097db641b483df86bcfa557a107f
    bindgen_sha=2ed4351c35dd9440308bbb02767d47ea278efe851a52465300f3c94f5b6c2a87
    ;;
  *) echo "Unsupported M5 tools platform: $(uname -s)/$arch" >&2; exit 1 ;;
esac
bindgen="wasm-bindgen-0.2.129-$arch-unknown-linux-musl"
mkdir -p "$dir"
cd "$dir"
curl -fsSL --retry 3 -o binaryen.tgz "https://github.com/WebAssembly/binaryen/releases/download/version_132/binaryen-version_132-$arch-linux.tar.gz"
curl -fsSL --retry 3 -o bindgen.tgz "https://github.com/wasm-bindgen/wasm-bindgen/releases/download/0.2.129/$bindgen.tar.gz"
sha256sum -c <<HASHES
$binaryen_sha  binaryen.tgz
$bindgen_sha  bindgen.tgz
HASHES
tar xf binaryen.tgz
tar xf bindgen.tgz
mkdir -p bin
for tool in wasm-opt wasm-dis; do ln -sf "$PWD/binaryen-version_132/bin/$tool" "bin/$tool"; done
ln -sf "$PWD/$bindgen/wasm-bindgen" bin/wasm-bindgen
npm install --no-audit --no-fund --prefix "$PWD" workerd@1.20261209.1
ln -sf "$PWD/node_modules/.bin/workerd" bin/workerd
echo "Add $PWD/bin to PATH for the M5 gate."
