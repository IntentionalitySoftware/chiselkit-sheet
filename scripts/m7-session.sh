#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -B tests/m7/session_controls.py
cargo build --release -p engine-facade-cli
if [[ "$*" != "--retry-regression cli" ]]; then
    if ! command -v workerd >/dev/null && [[ ! -x target/m6-tools/node_modules/.bin/workerd ]]; then
        npm install --no-audit --no-fund --prefix target/m6-tools workerd@1.20261209.1
    fi
    (cd facade/worker && npm ci --no-audit --no-fund && npm run build)
fi
if [[ "$*" == "--build" ]]; then
    exit 0
fi
exec python3 -Bu tests/m7/session.py "$@"
