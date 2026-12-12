#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export M5_SEED="${M5_SEED:-$(python3 -c 'import secrets; print(secrets.randbits(62))')}"
echo "==> M5 seed $M5_SEED (deep=${M5_DEEP:-0}, multi-host=${M5_MULTI_HOST:-0})"
cycles=(python3 -B tests/m5/cycles/run.py)
wasm=(python3 -B tests/m5/wasm/gate.py --seed "$M5_SEED")
tiers=(python3 -B tests/m5/tiers.py)
acyclic=(python3 -B tests/m5/acyclic/run.py --seed "$M5_SEED")
if [[ ${M5_DEEP:-0} == 1 ]]; then cycles+=(--deep); fi
python3 -B -m unittest discover -s tests/m5
python3 -B -m unittest discover -s tests/m5/wasm
"${cycles[@]}" --oracle-only
python3 -B tests/m5/cycles/depth_sweep.py --oracle-only
"${wasm[@]}" --oracle-only
"${tiers[@]}" --with-wasm --oracle-only
"${acyclic[@]}" --oracle-only
echo 'M5 referees OK (rules, pristine native and pristine wasm)'
if [[ ${1:-} == --oracle-only ]]; then exit 0; fi
echo '==> Starting M5 candidate steps'

cargo test --manifest-path tests/m5/cycles/native/Cargo.toml --no-default-features \
    --test unverified_budget --test tz_release

if [[ ${M5_MULTI_HOST:-0} == 1 ]]; then wasm+=(--multi-host); fi
e=0; w=0; t=0; c=0; d=0; a=0
python3 scripts/check-m2-evaluator.py || e=$?
"${wasm[@]}" || w=$?
if (( w == 0 )); then tiers+=(--with-wasm); fi
"${tiers[@]}" || t=$?
"${cycles[@]}" || c=$?
python3 -B tests/m5/cycles/depth_sweep.py || d=$?
"${acyclic[@]}" || a=$?
echo "M5 candidate exit codes: evaluator=$e wasm=$w tiers=$t cycles=$c"
echo "M5 depth sweep exit code: $d"
echo "M5 acyclic differential exit code: $a"
r=0
if (( w == 0 )); then
    python3 -B tests/m5/wasm/round1.py || r=$?
    echo "M5 red team WASM round 1 exit code: $r"
fi
(( e == 0 && w == 0 && t == 0 && c == 0 && r == 0 && d == 0 && a == 0 ))
