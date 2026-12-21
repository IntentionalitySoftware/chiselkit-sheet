#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/seeds.sh
export LC_ALL=C
profiles=(debug release)
scope=all
case ${1:-} in
    --m13-only|--m12-only|--m12-oracle-only|--m11-only|--m11-oracle-only|--m10-only|--m10-oracle-only|--m9b-only|--m9b-oracle-only|--m9-only|--m9-oracle-only|--m9-fuzz|--m8-only|--m7-only|--m7-oracle-only|--m6-only|--m6-oracle-only|--m5-only|--m5-oracle-only|--m4-only|--m2-frames-only|--through-m3) scope=${1#--}; shift ;;
esac
if (( $# )); then
    if [[ $# != 2 || $1 != --profile || ! $2 =~ ^(debug|release)$ ]]; then
        echo 'Usage: scripts/verify.sh [--m13-only|--m12-only|--m12-oracle-only|--m11-only|--m11-oracle-only|--m10-only|--m10-oracle-only|--m9b-only|--m9b-oracle-only|--m9-only|--m9-oracle-only|--m9-fuzz|--m8-only|--m7-only|--m7-oracle-only|--m6-only|--m6-oracle-only|--m5-only|--m5-oracle-only|--m4-only|--m2-frames-only|--through-m3] [--profile debug|release]' >&2
        exit 2
    fi
    profiles=("$2")
    export M4_PROFILE="$2"
fi

m7_model=0
if [[ $scope == all || $scope == m7-only ]]; then
    echo '==> Exhaustively checking the bounded M7 workbook protocol'
    scripts/m7-gate.sh model || m7_model=$?
fi

echo '==> Checking oracle contents'
bash tests/oracle-types.sh
bash scripts/check-oracle-types.sh oracle
actual=$(mktemp)
trap 'rm -f "$actual"' EXIT
find oracle -type f -print0 | sort -z | xargs -0 -r sha256sum > "$actual"
diff -u scripts/oracle.sha256 "$actual"
echo "Oracle OK ($(wc -l < "$actual") files)"

echo '==> Checking commit boundaries'
bash tests/boundaries.sh
scripts/check-boundaries.sh
python3 -B tests/ci_seeds.py

export CARGO_TARGET_DIR="$PWD/target"
run_m7() {
    local controls=0 candidate=0
    scripts/m7-gate.sh controls || controls=$?
    scripts/m7-gate.sh candidate || candidate=$?
    echo "M7 exit codes: model=$m7_model controls=$controls candidate=$candidate"
    ((m7_model == 0 && controls == 0 && candidate == 0))
}
if [[ $scope == m13-only ]]; then exec scripts/verify-m13.sh; fi
if [[ $scope == m12-only ]]; then exec scripts/verify-m12.sh; fi
if [[ $scope == m12-oracle-only ]]; then exec scripts/verify-m12.sh --oracle-only; fi
if [[ $scope == m11-only ]]; then exec scripts/verify-m11.sh; fi
if [[ $scope == m11-oracle-only ]]; then exec scripts/verify-m11.sh --oracle-only; fi
if [[ $scope == m10-only ]]; then exec scripts/verify-m10.sh; fi
if [[ $scope == m10-oracle-only ]]; then exec scripts/verify-m10.sh --oracle-only; fi
if [[ $scope == m9b-only ]]; then exec scripts/verify-m9b.sh; fi
if [[ $scope == m9b-oracle-only ]]; then exec scripts/verify-m9b.sh --oracle-only; fi
if [[ $scope == m9-only ]]; then exec scripts/verify-m9.sh; fi
if [[ $scope == m9-oracle-only ]]; then exec scripts/verify-m9.sh --oracle-only; fi
if [[ $scope == m9-fuzz ]]; then exec scripts/verify-m9.sh --m9-fuzz; fi
if [[ $scope == m8-only ]]; then exec scripts/verify-m8.sh; fi
if [[ $scope == m7-only ]]; then run_m7; exit; fi
if [[ $scope == m7-oracle-only ]]; then exec scripts/m7-gate.sh controls; fi
if [[ $scope == m6-only ]]; then exec scripts/verify-m6.sh; fi
if [[ $scope == m6-oracle-only ]]; then exec scripts/verify-m6.sh --oracle-only; fi
if [[ $scope == m2-frames-only ]]; then
    python3 scripts/check-m2-evaluator.py
    for profile in "${profiles[@]}"; do
        python3 scripts/check-m2-native-frames.py --profile "$profile"
    done
    for profile in "${profiles[@]}"; do
        # DAV-25 PR 4: the partial-pass entry in the zero-tier build and the tier build it ships in.
        for features in "" "--features tier"; do
            # shellcheck disable=SC2086
            cargo run --quiet --manifest-path crates/diff-harness/m14/partial/Cargo.toml \
                --profile "$([[ $profile == debug ]] && echo dev || echo release)" $features \
                --target-dir "${CARGO_TARGET_DIR:-target}/m14-partial"
        done
    done
    exit 0
fi
if [[ $scope == m5-only ]]; then exec scripts/verify-m5.sh; fi
if [[ $scope == m5-oracle-only ]]; then exec scripts/verify-m5.sh --oracle-only; fi
run_m4() {
    echo '==> Checking M4 labels, semantic addressability, oracle parity and token budgets'
    cargo test --release -p engine-core --lib || return 1
    python3 -B -m unittest discover -s tests/m4 || return 1
    local campaign=0 spills=0 detection=0 patches=0 layouts=0 names=0 novel=0
    python3 -B tests/m4/gate.py || campaign=$?
    ((campaign == 0 || campaign == 3)) || return "$campaign"
    local profile=${M4_PROFILE:-release}
    python3 -B tests/m4/red_spill_diff.py --already-built || spills=$?
    python3 -B tests/m4/red_detection.py --already-built --seed "$M4_SEED" || detection=$?
    cargo test --profile "${profile/debug/dev}" --manifest-path crates/diff-harness/m4/candidate/Cargo.toml \
        --test red_patches || patches=$?
    echo "M4 red team $profile: spill-diff=$spills detection=$detection patches=$patches"
    python3 -B tests/m4/round2_detection.py --already-built --seed "$M4_SEED" || layouts=$?
    cargo test --profile "${profile/debug/dev}" --manifest-path crates/diff-harness/m4/candidate/Cargo.toml \
        --test round2_names || names=$?
    echo "M4 round 2 $profile: layouts=$layouts names=$names"
    local test failures=0
    for test in extents headers statements freight; do
        python3 -B "tests/m4/round3_$test.py" --already-built --seed "$M4_SEED" || ((failures+=1))
    done
    echo "M4 round 3 $profile: $failures/4 suites failed"
    local reducers=0
    if [[ ${M4_DEEP:-0} == 1 ]]; then
        for test in red_detection round2_detection round3_statements; do
            python3 -B "tests/m4/$test.py" --already-built --seed "$M4_SEED" --small || ((reducers+=1))
        done
        for stops in 9 10; do
            python3 -B tests/m4/round3_freight.py --already-built --seed "$M4_SEED" --stops "$stops" || ((reducers+=1))
        done
        echo "M4 locked reducers $profile: $reducers/5 suites failed"
    fi
    python3 -B tests/m4/advisory.py --already-built --seed "$M4_SEED" || novel=$?
    local round4=0
    for test in headers statements; do
        python3 -B "tests/m4/round4_$test.py" --already-built --seed "$M4_SEED" || ((round4+=1))
    done
    cargo test --profile "${profile/debug/dev}" --manifest-path crates/diff-harness/m4/candidate/Cargo.toml \
        --test round4_patch || ((round4+=1))
    echo "M4 round 4 $profile: $round4/3 suites failed"
    echo "M4 $profile: original=$campaign novel-safety=$novel"
    ((campaign == 0 && spills == 0 && detection == 0 && patches == 0 && layouts == 0 && names == 0 && failures == 0 && reducers == 0 && novel == 0 && round4 == 0))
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
failed=0
python3 -B tests/m3/gate.py --profile "${profiles[@]}" || failed=1

echo '==> Checking M3 red-team regressions'
for profile in "${profiles[@]}"; do
    campaign=(--micro-only)
    if [[ ${M3_DEEP:-0} == 1 ]]; then
        campaign=(--seed "${M3_SEED:-$M2_SEED}")
    fi
    a=0; b=0; static=0
    python3 -B tests/m3/redteam_lineage.py --profile "$profile" || a=$?
    python3 -B scripts/m3-integrity-campaign.py --profile "$profile" "${campaign[@]}" || b=$?
    python3 -B tests/m3/static_integrity.py --profile "$profile" || static=$?
    echo "M3 red team $profile: lineage=$a integrity=$b static=$static"
    if (( a || b || static )); then failed=1; fi
done
if [[ ${M3_DEEP:-0} == 1 && " ${profiles[*]} " == *" release "* ]]; then
    python3 -B tests/m3/large_bench.py --seed "${M3_SEED:-$M2_SEED}" || failed=1
fi
echo '==> Checking final M3 selector, template and lazy-query regressions'
for profile in "${profiles[@]}"; do
    selectors=0; templates=0; lazy=0
    python3 -B tests/m3/round2_selectors.py --profile "$profile" || selectors=$?
    python3 -B scripts/m3-template-round2.py --profile "$profile" || templates=$?
    python3 -B tests/m3/lazy_schedule.py --profile "$profile" || lazy=$?
    echo "M3 round 2 $profile: selectors=$selectors templates=$templates lazy=$lazy"
    if (( selectors || templates || lazy )); then failed=1; fi
done
echo '==> Checking M3 probe context, formula metadata and query isolation'
for profile in "${profiles[@]}"; do
    context=0; metadata=0; isolation=0
    python3 -B tests/m3/round3_context.py --profile "$profile" || context=$?
    python3 -B tests/m3/round3_metadata.py --profile "$profile" || metadata=$?
    cargo test --quiet --manifest-path crates/diff-harness/m3/candidate/Cargo.toml \
        --profile "${profile/debug/dev}" --test isolation || isolation=$?
    echo "M3 round 3 $profile: context=$context metadata=$metadata isolation=$isolation"
    if (( context || metadata || isolation )); then failed=1; fi
done
if [[ $scope == through-m3 ]]; then exit "$failed"; fi
m4=0; m5=0; m6=0; m7=0; m8=0; m9=0; m9b=0; m10=0; m11=0; m12=0; m13=0
run_m4 || m4=$?
scripts/verify-m5.sh || m5=$?
scripts/verify-m6.sh || m6=$?
run_m7 || m7=$?
scripts/verify-m8.sh || m8=$?
scripts/verify-m9.sh || m9=$?
scripts/verify-m9b.sh || m9b=$?
scripts/verify-m10.sh || m10=$?
scripts/verify-m11.sh || m11=$?
scripts/verify-m12.sh || m12=$?
scripts/verify-m13.sh || m13=$?
echo "Semantic gates: M3=$failed M4=$m4 M5=$m5 M6=$m6 M7=$m7 M8=$m8 M9=$m9 M9b=$m9b M10=$m10 M11=$m11 M12=$m12 M13=$m13"
((failed == 0 && m4 == 0 && m5 == 0 && m6 == 0 && m7 == 0 && m8 == 0 && m9 == 0 && m9b == 0 && m10 == 0 && m11 == 0 && m12 == 0 && m13 == 0))
