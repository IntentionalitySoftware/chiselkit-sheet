#!/usr/bin/env bash
# M10 hosted sessions gate (docs/contracts/m10.md). Oracle-side controls first;
# then the candidate is built once and every candidate step runs and reports,
# and the gate fails if any failed.
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C CARGO_TARGET_DIR="$PWD/target"
oracle_only=0
for arg in "$@"; do
    case $arg in
        --oracle-only) oracle_only=1 ;;
        *) echo "Usage: scripts/verify-m10.sh [--oracle-only]" >&2; exit 2 ;;
    esac
done
export M10_SEED="${M10_SEED:-$(python3 -c 'import secrets; print(secrets.randbits(62))')}"
echo "==> M10 seed $M10_SEED"
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node npm cargo wasm-bindgen wasm-opt wasm-dis; do
    command -v "$tool" >/dev/null || {
        echo "M10 requires $tool (see docs/contracts/m10.md §14 and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done
if ! command -v workerd >/dev/null && [[ ! -x target/m6-tools/node_modules/.bin/workerd ]]; then
    npm install --no-audit --no-fund --prefix target/m6-tools workerd@1.20261209.1
fi

echo '==> M10 evaluator pins, release check, harness and detector controls'
python3 -B scripts/check-m2-evaluator.py
(cd tests/m10 && python3 -B controls.py)
scripts/m7-gate.sh controls
echo 'M10 controls OK (pins, release-check mutants, schema subset, envelope checker, workerd harness on the mock with biting detectors, M7 trace controls)'
if (( oracle_only )); then exit 0; fi

echo '==> Building the M10 candidate (M8 reference session and sheets/worker)'
build=0
python3 -B tests/m9/build.py || build=$?
if (( build == 0 )); then
    if [[ -f sheets/worker/package.json ]]; then
        (cd sheets/worker && npm ci --no-audit --no-fund && npm run build) || build=$?
    else
        echo 'M10 FAIL build: sheets/worker/package.json does not exist (no hosted sessions Worker)'
        build=1
    fi
fi
export M10_BUILT=1
steps=(deploy contract envelope sessions tenancy exactly_once durability recycling destroy)
codes=("build=$build")
failed=$build
for step in "${steps[@]}"; do
    rc=0
    if (( build )); then
        rc=99
        echo "M10 FAIL $step: not run (the build failed)"
    else
        echo "==> M10 step $step"
        (cd tests/m10 && python3 -B "$step.py") || rc=$?
    fi
    codes+=("$step=$rc")
    if (( rc )); then failed=1; fi
done
echo "M10 candidate exit codes: ${codes[*]}"
((failed == 0))
echo 'M10 gate OK'
