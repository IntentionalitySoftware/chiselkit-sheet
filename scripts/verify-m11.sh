#!/usr/bin/env bash
# M11 usable-grid gate (docs/contracts/m11.md). Oracle-side controls first (pins, the pristine
# register, the checkers on synthetic bad answers); then the candidate is built once and every
# candidate step runs and reports, and the gate fails if any failed.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/seeds.sh
export LC_ALL=C CARGO_TARGET_DIR="$PWD/target"
oracle_only=0
for arg in "$@"; do
    case $arg in
        --oracle-only) oracle_only=1 ;;
        *) echo "Usage: scripts/verify-m11.sh [--oracle-only]" >&2; exit 2 ;;
    esac
done
echo "==> M11 seed $M11_SEED"
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node npm cargo wasm-bindgen wasm-opt wasm-dis; do
    command -v "$tool" >/dev/null || {
        echo "M11 requires $tool (see docs/contracts/m10.md §14 and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done
if ! command -v workerd >/dev/null && [[ ! -x target/m6-tools/node_modules/.bin/workerd ]]; then
    npm install --no-audit --no-fund --prefix target/m6-tools workerd@1.20261209.1
fi

echo '==> M11 evaluator pins, pristine oracle, register and checker controls'
python3 -B scripts/check-m2-evaluator.py
cargo build --quiet --release --locked --manifest-path crates/diff-harness/m11/oracle/Cargo.toml
export M11_ORACLE="$CARGO_TARGET_DIR/release/m11-oracle"
(cd tests/m11 && python3 -B register.py)
(cd tests/m11 && python3 -B controls.py)
echo 'M11 controls OK (pins, register against pristine, change checker, viewer, register cut, General rule, M10 contract additions)'
if (( oracle_only )); then exit 0; fi

echo '==> Building the M11 candidate (sheets/worker and the engine-core reference)'
build=0
python3 -B tests/m9/build.py || build=$?
if (( build == 0 )); then
    if [[ -f sheets/worker/package.json ]]; then
        (cd sheets/worker && npm ci --no-audit --no-fund && npm run build) || build=$?
    else
        echo 'M11 FAIL build: sheets/worker/package.json does not exist'
        build=1
    fi
fi
reference=0
cargo build --quiet --release --locked --manifest-path crates/diff-harness/m11/reference/Cargo.toml || reference=$?
export M11_REFERENCE="$CARGO_TARGET_DIR/release/m11-reference" M10_BUILT=1
steps=(contract structure formats changes undo agent durability upgrade names)
codes=("build=$build")
failed=$build
for step in "${steps[@]}"; do
    rc=0
    if (( build )) || [[ $step == agent && $reference != 0 ]]; then
        rc=99
        echo "M11 FAIL $step: not run (the build failed)"
    else
        echo "==> M11 step $step"
        (cd tests/m11 && python3 -B "$step.py") || rc=$?
    fi
    codes+=("$step=$rc")
    if (( rc )); then failed=1; fi
done
echo "M11 candidate exit codes: ${codes[*]}"
((failed == 0))
echo 'M11 gate OK'
