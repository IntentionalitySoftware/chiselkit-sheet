#!/usr/bin/env bash
# M12 production-polish gate (docs/contracts/m12.md). Oracle-side controls first (the release
# check's M12 mutants, the earlier contract checks accepting exactly M12's additions, the diffLimit
# cut rule, the populated-cell count, the release-notes check, the time-zone expectations, the
# import file generators and the instance hook's memory reading); then the candidate is built once
# and every candidate step runs and reports, and the gate fails if any failed.
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/seeds.sh
export LC_ALL=C CARGO_TARGET_DIR="$PWD/target"
oracle_only=0
for arg in "$@"; do
    case $arg in
        --oracle-only) oracle_only=1 ;;
        *) echo "Usage: scripts/verify-m12.sh [--oracle-only]" >&2; exit 2 ;;
    esac
done
echo "==> M12 seed $M12_SEED"
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node npm cargo wasm-bindgen wasm-opt wasm-dis; do
    command -v "$tool" >/dev/null || {
        echo "M12 requires $tool (see docs/contracts/m10.md §14 and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done
if ! command -v workerd >/dev/null && [[ ! -x target/m6-tools/node_modules/.bin/workerd ]]; then
    npm install --no-audit --no-fund --prefix target/m6-tools workerd@1.20261209.1
fi

echo '==> M12 controls (release check, contract additions, diffLimit rule, counts, notes, time zones, generators, hook)'
(cd tests/m12 && python3 -B controls.py)
echo 'M12 controls OK'
if (( oracle_only )); then exit 0; fi

echo '==> Building the M12 candidate (sheets/worker)'
build=0
python3 -B tests/m9/build.py || build=$?
if (( build == 0 )); then
    if [[ -f sheets/worker/package.json ]]; then
        (cd sheets/worker && npm ci --no-audit --no-fund && npm run build) || build=$?
    else
        echo 'M12 FAIL build: sheets/worker/package.json does not exist'
        build=1
    fi
fi
export M10_BUILT=1
steps=(contract fork stats diff imports limits timezone ops coldopen)
codes=("build=$build")
failed=$build
for step in "${steps[@]}"; do
    rc=0
    if (( build )); then
        rc=99
        echo "M12 FAIL $step: not run (the build failed)"
    else
        echo "==> M12 step $step"
        (cd tests/m12 && python3 -B "$step.py") || rc=$?
    fi
    codes+=("$step=$rc")
    if (( rc )); then failed=1; fi
done
echo "M12 candidate exit codes: ${codes[*]}"
((failed == 0))
echo 'M12 gate OK'
