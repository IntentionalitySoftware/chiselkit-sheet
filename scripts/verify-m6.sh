#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export M6_SEED="${M6_SEED:-$(python3 -c 'import secrets; print(secrets.randbits(53))')}"
echo "==> M6 seed $M6_SEED (deep=${M6_DEEP:-0})"
if ! command -v workerd >/dev/null && [[ ! -x target/m6-tools/node_modules/.bin/workerd ]]; then
    npm install --no-audit --no-fund --prefix target/m6-tools workerd@1.20261209.1
fi
python3 -B -m unittest discover -s tests/m6
exec python3 -Bu tests/m6/run.py "$@"
