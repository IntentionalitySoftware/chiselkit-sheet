#!/usr/bin/env bash
# M9 hardening gate (docs/contracts/m9.md). Oracle-side controls first; every
# candidate step then runs and reports, and the gate fails if any failed.
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C CARGO_TARGET_DIR="$PWD/target"
fuzz=()
oracle_only=0
for arg in "$@"; do
    case $arg in
        --m9-fuzz) fuzz=(--m9-fuzz) ;;
        --oracle-only) oracle_only=1 ;;
        *) echo "Usage: scripts/verify-m9.sh [--oracle-only] [--m9-fuzz]" >&2; exit 2 ;;
    esac
done
export M9_SEED="${M9_SEED:-$(python3 -c 'import secrets; print(secrets.randbits(62))')}"
echo "==> M9 seed $M9_SEED (fuzz=${fuzz[*]:-gate budget})"
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node npm bun wasm-bindgen wasm-opt wasm-dis workerd; do
    command -v "$tool" >/dev/null || {
        echo "M9 requires $tool (see docs/contracts/m9.md and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done

echo '==> M9 evaluator pins, deviation register and oracle-side controls'
python3 -B scripts/check-m2-evaluator.py
python3 -B tests/m9/register_check.py --oracle-only
python3 -B tests/m9/cancellation.py --oracle-only
python3 -B tests/m9/nan_render.py --oracle-only
python3 -B tests/m9/fuzz.py controls
python3 -B tests/m9/cycles.py --oracle-only
python3 -B tests/m9/verify_round1.py --oracle-only
python3 -B tests/m9/lambda_hosts.py --oracle-only
python3 -B tests/m9/text_cap.py --oracle-only
scripts/m7-gate.sh controls
echo 'M9 controls OK (register oracle values, unlisted and unimplemented deviation controls, cancellation rewrite, nan-render rule, fuzz detectors, fuzz WASM-leg trap/alloc/hang/mismatch detectors, round-1 and text-cap generators)'
if (( oracle_only )); then exit 0; fi

echo '==> Starting M9 candidate steps'
python3 -B tests/m9/build.py
register=0; cancellation=0; nanrender=0; invariants=0; fuzzing=0; fuzzwasm=0; plain=0; worker=0; cycles=0; durable=0
round1=0; lambdas=0; textcap=0
python3 -B tests/m9/register_check.py || register=$?
python3 -B tests/m9/cancellation.py --no-wiring || cancellation=$?
python3 -B tests/m9/nan_render.py --no-wiring || nanrender=$?
python3 -B tests/m9/invariants.py || invariants=$?
python3 -B tests/m9/fuzz.py candidate --no-build "${fuzz[@]}" || fuzzing=$?
python3 -B tests/m9/fuzz.py wasm --no-build "${fuzz[@]}" || fuzzwasm=$?
python3 -B tests/m9/worker_trap.py || worker=$?
python3 -B tests/m9/plain.py || plain=$?
python3 -B tests/m9/cycles.py || cycles=$?
python3 -B tests/m9/verify_round1.py || round1=$?
python3 -B tests/m9/lambda_hosts.py || lambdas=$?
python3 -B tests/m9/text_cap.py || textcap=$?
durable_codes=()
for step in identity bundle limits receipts whole_column deploy snapshots; do
    rc=0
    (cd tests/m9/durable && python3 -B "$step.py") || rc=$?
    durable_codes+=("$step=$rc")
    if (( rc )); then durable=1; fi
done
echo "M9 candidate exit codes: register=$register cancellation=$cancellation nan_render=$nanrender invariants=$invariants fuzz=$fuzzing fuzz_wasm=$fuzzwasm worker=$worker plain=$plain cycles=$cycles round1=$round1 lambda_hosts=$lambdas text_cap=$textcap"
echo "M9 durability exit codes: ${durable_codes[*]}"
((register == 0 && cancellation == 0 && nanrender == 0 && invariants == 0 && fuzzing == 0 && fuzzwasm == 0 && plain == 0 && worker == 0 && cycles == 0 && durable == 0 && round1 == 0 && lambdas == 0 && textcap == 0))
echo 'M9 gate OK'
