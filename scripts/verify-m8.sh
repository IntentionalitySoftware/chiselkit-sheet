#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
echo '==> M8 fixture identities and evaluator controls'
(cd tests/m8/fixtures && sha256sum -c SHA256SUMS)
python3 -B scripts/check-m2-evaluator.py
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node wasm-bindgen wasm-opt wasm-dis; do
    command -v "$tool" >/dev/null || {
        echo "M8 requires $tool (see docs/contracts/m8.md and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done
cargo test --release --locked --manifest-path tests/m8/Cargo.toml --test roundtrip
exec python3 -Bu tests/m8/run.py
