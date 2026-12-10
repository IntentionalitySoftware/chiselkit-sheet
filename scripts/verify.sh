#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C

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
echo '==> Running pinned upstream base suite'
cargo test --quiet --locked --manifest-path oracle/ironcalc-upstream/Cargo.toml -p ironcalc_base

echo '==> Running oracle-vs-oracle and perturbation self-checks'
cargo test -p diff-harness

echo '==> Comparing engine-core with the oracle'
python3 scripts/check-parity-deps.py
cargo test --manifest-path crates/diff-harness/engine-check/Cargo.toml

echo '==> Checking M2 transactions, incrementality and SQLite replay'
debug=0
python3 -B tests/m2/gate.py || debug=$?

echo '==> Comparing release cycle placement to the release oracle'
release=0
python3 -B scripts/m2-stack-audit.py --profile release || release=$?
printf 'M2 gate exit codes: transactions=%d release-parity=%d\n' "$debug" "$release"
((debug == 0 && release == 0))
