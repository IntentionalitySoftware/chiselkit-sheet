# Committed CI seed set (Noggin 2026-12-14). Sourced by scripts/verify.sh and scripts/verify-m*.sh.
#
# Every randomized gate step draws from one of these variables, so a commit gives the same result
# on every blocking run. A variable already set in the environment wins; the value "random" draws
# a fresh seed and prints it, which is how the non-blocking seed exploration runs
# (.github/workflows/explore.yml, docs/ci.md). tests/ci_seeds.py checks that the blocking workflow
# sets none of them and that no verify script draws its own.
committed_seed() {
    local name=$1 value=$2 bits=$3
    local current=${!name:-$value}
    if [[ $current == random ]]; then
        current=$(python3 -c "import secrets; print(secrets.randbits($bits) or 1)")
        echo "==> exploration seed $name=$current" >&2
    fi
    export "$name=$current"
}
committed_seed M2_SEED 49158621578 62
committed_seed M4_SEED 49158621578 62
committed_seed M5_SEED 49158621578 62
committed_seed M6_SEED 49158621578 53
committed_seed M9_SEED 49158621578 62
committed_seed M9B_SEED 49158621578 62
committed_seed M10_SEED 49158621578 62
committed_seed M11_SEED 49158621578 62
committed_seed M12_SEED 49158621578 62
committed_seed M13_SEED 49158621578 62
committed_seed PROPTEST_RNG_SEED 49158621578 63
