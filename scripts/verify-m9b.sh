#!/usr/bin/env bash
# M9b gate (docs/contracts/m9b.md): bounded whole-column and whole-row operands. Oracle-side
# controls first; every candidate step then runs and reports, and the gate fails if any failed.
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C CARGO_TARGET_DIR="$PWD/target"
oracle_only=0
for arg in "$@"; do
    case $arg in
        --oracle-only) oracle_only=1 ;;
        *) echo "Usage: scripts/verify-m9b.sh [--oracle-only]" >&2; exit 2 ;;
    esac
done
export M9B_SEED="${M9B_SEED:-$(python3 -c 'import secrets; print(secrets.randbits(62))')}"
echo "==> M9b seed $M9B_SEED (${M9B_BOOKS:-60} generated books)"
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node npm wasm-bindgen wasm-opt workerd; do
    command -v "$tool" >/dev/null || {
        echo "M9b requires $tool (see docs/contracts/m9b.md and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done

echo '==> M9b evaluator pins and oracle-side controls'
python3 -B scripts/check-m2-evaluator.py
python3 -B tests/m9b/parity.py --oracle-only
python3 -B tests/m9b/memory.py --oracle-only
python3 -B tests/m9/register_check.py --only xlookup-computed- --oracle-only
echo 'M9b controls OK (M9b pins, pristine on both targets, naive-clip discrimination, grader, pristine WASM and hosted materializing-book memory controls, XLOOKUP register entries and their cut wiring)'
if (( oracle_only )); then exit 0; fi

echo '==> Starting M9b candidate steps'
python3 -B tests/m9/build.py
parity=0; memory=0; xlookup=0; keyed=0
python3 -B tests/m9b/parity.py --no-build || parity=$?
python3 -B tests/m9b/keyed.py || keyed=$?
python3 -B tests/m9b/memory.py || memory=$?
python3 -B tests/m9/register_check.py --only xlookup-computed- || xlookup=$?
echo "M9b candidate exit codes: parity=$parity keyed=$keyed memory=$memory xlookup_register=$xlookup"
((parity == 0 && keyed == 0 && memory == 0 && xlookup == 0))
echo 'M9b gate OK'
