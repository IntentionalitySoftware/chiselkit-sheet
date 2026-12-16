#!/usr/bin/env bash
# Install the agent benchmark kit and key under ~/chiselkit-bench (or $CHISELKIT_BENCH).
# Prerequisites: run setup-tools.sh once (venv with openpyxl, LibreOffice and workerd under tools/), and build the Sheet worker:
#   (cd sheets/worker && npm ci && npm run build)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
bench="${CHISELKIT_BENCH:-$HOME/chiselkit-bench}"
node_bin="$(command -v node)"
dist="$repo/sheets/worker/dist"
[[ -f "$dist/sheets.mjs" ]] || { echo "build sheets/worker first (npm ci && npm run build)" >&2; exit 1; }
[[ -x "$bench/venv/bin/python" ]] || { echo "run bench/agent/setup-tools.sh first" >&2; exit 1; }

rm -rf "$bench/kit"
mkdir -p "$bench/kit/bin" "$bench/kit/lib" "$bench/kit/engine" "$bench/kit/data" "$bench/runs"
cp "$dist"/sheets.mjs "$dist"/engine.wasm "$dist"/wrangler.json "$dist"/contract.json "$dist"/contract.ts "$bench/kit/engine/"
cp "$here"/kit/lib/* "$bench/kit/lib/"
cp "$here/kit/FILE-TOOLS.md" "$bench/kit/"
sed -i '' "s|NODE_PLACEHOLDER|$node_bin|" "$bench/kit/lib/session.py"
ln -s "$bench/tools/node_modules/.bin/workerd" "$bench/kit/bin/workerd"
printf '#!/bin/sh\nexec "%s" "%s/lib/sheet.mjs" "$@"\n' "$node_bin" "$bench/kit" > "$bench/kit/bin/sheet"
printf '#!/bin/sh\nexec "%s" "%s/lib/session.py" "$@"\n' "$bench/venv/bin/python" "$bench/kit" > "$bench/kit/bin/session"
chmod +x "$bench/kit/bin/sheet" "$bench/kit/bin/session" "$bench/kit/lib/sheet.mjs" "$bench/kit/lib/session.py"

# key side: never referenced from kit/. Lives outside the bench folder by default so agents under test cannot browse it.
key="${CHISELKIT_KEY:-$HOME/chiselkit-key}"
mkdir -p "$key"
cp -R "$here"/key/. "$key/"
cp "$here"/fixtures/*.py "$here"/replay/*.py "$key/"
[[ -f "$key/fixtures/dcf-a.xlsx" ]] || "$bench/venv/bin/python" "$key/build_fixtures.py" >/dev/null
[[ -f "$key/fixtures/network.xlsx" ]] || "$bench/venv/bin/python" "$key/build_fixtures.py" network >/dev/null
fx="$key/fixtures"
cp "$fx/dcf-a.xlsx" "$fx/dcf-d.xlsx" "$fx/budget.xlsx" "$fx/transactions.csv" "$fx/summary-template.xlsx" "$fx/network.xlsx" "$bench/kit/data/"
echo "installed: $bench/kit and $key"
