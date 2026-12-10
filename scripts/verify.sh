#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C
profiles=(debug release)
scope=all
case ${1:-} in
    --m4-only|--through-m3) scope=${1#--}; shift ;;
esac
if (( $# )); then
    if [[ $# != 2 || $1 != --profile || ! $2 =~ ^(debug|release)$ ]]; then
        echo 'Usage: scripts/verify.sh [--m4-only|--through-m3] [--profile debug|release]' >&2
        exit 2
    fi
    profiles=("$2")
fi

echo '==> Checking oracle contents'
if [[ -n $(find oracle ! -type f ! -type d -printf x -quit) ]]; then
    echo 'Oracle must contain only regular files and directories' >&2
    exit 1
fi
actual=$(mktemp)
trap 'rm -f "$actual"' EXIT
find oracle -type f -print0 | sort -z | xargs -0 -r sha256sum > "$actual"
diff -u scripts/oracle.sha256 "$actual"
echo "Oracle OK ($(wc -l < "$actual") files)"

echo '==> Checking commit boundaries'
scripts/check-boundaries.sh

export CARGO_TARGET_DIR="$PWD/target"
run_m4() {
    echo '==> Checking M4 labels, semantic addressability, oracle parity and token budgets'
    python3 -B -m unittest discover -s tests/m4 &&
        python3 -B tests/m4/gate.py
}
if [[ $scope == m4-only ]]; then
    run_m4
    exit
fi
if [[ ${profiles[0]} == debug ]]; then
    echo '==> Running pinned upstream base suite'
    cargo test --quiet --locked --manifest-path oracle/ironcalc-upstream/Cargo.toml -p ironcalc_base

    echo '==> Running oracle-vs-oracle and perturbation self-checks'
    cargo test -p diff-harness

    echo '==> Comparing engine-core with the oracle'
    python3 scripts/check-parity-deps.py
    cargo test --manifest-path crates/diff-harness/engine-check/Cargo.toml
fi

export M2_SEED="${M2_SEED:-$(python3 -c 'import secrets; print(secrets.randbits(62))')}"
echo "M2 seed: $M2_SEED"
failed=0
results=()
for profile in "${profiles[@]}"; do
    echo "==> Checking $profile transactions against the $profile oracle and SQLite replay"
    rc=0
    python3 -B tests/m2/gate.py --profile "$profile" || rc=$?
    results+=("$profile=$rc")
    if (( rc )); then failed=1; fi
done

echo '==> Checking for evaluator and recursion hooks'
rc=0
python3 scripts/check-m2-evaluator.py || rc=$?
echo "M2 gate exit codes: ${results[*]} evaluator=$rc"
((failed == 0 && rc == 0))

echo '==> Checking M3 referee controls, lineage, integrity and release latency'
python3 -B -m unittest discover -s tests/m3
m3=0
python3 -B tests/m3/gate.py --profile "${profiles[@]}" || m3=$?
if [[ $scope == through-m3 ]]; then exit "$m3"; fi
m4=0
run_m4 || m4=$?
echo "Semantic gates: M3=$m3 M4=$m4"
((m3 == 0 && m4 == 0))
