#!/usr/bin/env bash
# M13 equivalence and replay gate (docs/contracts/m13.md). The candidate is built once (the Worker's
# engine.wasm and the native m13 host in release and debug); then the history lock, the controls
# (known faults the gate must catch), the gate on every host (WASM in Node and Bun, native release on
# every family, native debug on the small ones) and the Worker leg in local workerd run and report,
# and the gate fails if any failed. Hosts and family groups run in parallel (M13_JOBS, default nproc).
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/seeds.sh
export LC_ALL=C CARGO_TARGET_DIR="$PWD/target"
committed_scale=${M13_SCALE:-1}
echo "==> M13 seed $M13_SEED scale $committed_scale"
if [[ -d $HOME/.cache/sheet-m5-tools/bin ]]; then
    export PATH="$PATH:$HOME/.cache/sheet-m5-tools/bin"
fi
for tool in node npm bun cargo wasm-opt; do
    command -v "$tool" >/dev/null || {
        echo "M13 requires $tool (see docs/contracts/m13.md §9 and scripts/install-m5-wasm-tools.sh)" >&2
        exit 1
    }
done
if ! command -v workerd >/dev/null && [[ ! -x target/m6-tools/node_modules/.bin/workerd ]]; then
    npm install --no-audit --no-fund --prefix target/m6-tools workerd@1.20261209.1
fi
out=target/m13/run
rm -rf "$out"
mkdir -p "$out"
start=$SECONDS

echo '==> M13 history lock'
lock=0
node tests/m13/gate.mjs --lock-only || lock=$?

echo '==> Building the M13 candidate (sheets/worker engine.wasm, native m13 host release and debug)'
build=0
if [[ -f sheets/worker/package.json ]]; then
    (cd sheets/worker && npm ci --no-audit --no-fund && npm run build) || build=$?
else
    echo 'M13 FAIL build: sheets/worker/package.json does not exist'
    build=1
fi
for profile in release dev; do
    cargo build --quiet --profile "$profile" --manifest-path crates/diff-harness/m13/Cargo.toml --target-dir "$CARGO_TARGET_DIR" || build=$?
done
# contract §5 W1: the work counters, when the Builder has added them, in a native test build only
counters=
if grep -q '^work_counters *=' crates/engine-wasm/Cargo.toml; then
    cargo build --quiet --release --manifest-path crates/diff-harness/m13/Cargo.toml --features engine-wasm/work_counters \
        --target-dir "$CARGO_TARGET_DIR/m13-counters" || build=$?
    counters=$CARGO_TARGET_DIR/m13-counters/release/m13-native
else
    echo 'M13 SKIPPED coverage and work-count ratchets: crates/engine-wasm has no work_counters feature (contract §5 W1)'
fi
export M10_BUILT=1
wasm=sheets/worker/dist/engine.wasm
# contract §2.5: with a v2 digest (decision B, DAV-25 PR 7) the Worker leg also upgrades from each
# pinned build before it (expect.json digest.upgradeFrom); M13_UPGRADE_FROM="<commit> ..." forces it
upgrade=()
digest=v1
if (( ! build )); then digest=$(node tests/m13/gate.mjs --host "wasm:$wasm" --digest-probe) || build=1; fi
if [[ $digest == v2 || -n ${M13_UPGRADE_FROM:-} ]]; then
    read -ra froms <<< "${M13_UPGRADE_FROM:-$(node -p '[].concat(require("./tests/m13/expect.json").digest.upgradeFrom).join(" ")')}"
    for from in "${froms[@]}"; do
        old=$PWD/target/m13/upgrade-from-${from:0:12}
        if [[ $(git -C "$old" rev-parse HEAD 2>/dev/null) != "$(git rev-parse --verify --quiet "$from^{commit}")" ]]; then
            git worktree remove --force "$old" 2>/dev/null || rm -rf "$old"
            git worktree prune
            git cat-file -e "$from^{commit}" 2>/dev/null || git fetch --quiet --depth 1 origin "$from" || build=$?
            git worktree add --quiet --detach "$old" "$from" || build=$?
        fi
        echo "==> Building the upgrade-from Worker at $from (contract §2.5)"
        (cd "$old/sheets/worker" && export CARGO_TARGET_DIR="$PWD/../../../upgrade-target" && \
            npm ci --no-audit --no-fund && npm run build) || build=$?
        upgrade+=(--upgrade-from "$old/sheets/worker/dist")
    done
else
    echo 'M13 SKIPPED mixed v1/v2 digest legs: the engine has no v2 digest (contract §2.5, DAV-25 PR 7)'
fi
built=$((SECONDS - start))

codes=("lock=$lock" "build=$build")
failed=$((lock || build))
if (( build )); then
    echo 'M13 FAIL: not run (the build failed)'
    echo "M13 exit codes: ${codes[*]}"
    exit 1
fi

echo '==> M13 controls (each known fault must be caught for its stated reason)'
controls=0
node tests/m13/controls.mjs --host "wasm:$wasm" || controls=$?
codes+=("controls=$controls")
((failed |= controls)) || true

echo '==> M13 equivalence and replay: WASM in Node and Bun, native release and debug'
small=literal,spills,collisions,volatile,cycles,structural,dynrefs,generated
groups=(fixture-dcf fixtures wholecol ledger,report "$small")
jobs=$out/jobs
: > "$jobs"
for g in "${groups[@]}"; do
    echo "node wasm:$wasm $g" >> "$jobs"
    echo "bun wasm:$wasm $g" >> "$jobs"
    echo "node native:$CARGO_TARGET_DIR/release/m13-native $g" >> "$jobs"
    if [[ -n $counters ]]; then echo "node native:$counters $g" >> "$jobs"; fi
done
echo "node native:$CARGO_TARGET_DIR/debug/m13-native $small" >> "$jobs"
run_one() {
    local runtime=$1 host=$2 group=$3 name
    local build=release production=()
    [[ $host == */debug/* ]] && build=debug
    [[ $host == */m13-counters/* ]] && build=counters && production=(--counters-required)
    [[ $host == wasm:* ]] && production=(--production)
    name=$runtime-${host%%:*}-$build-${group//,/+}
    if "$runtime" tests/m13/gate.mjs --host "$host" --only "$group" "${production[@]}" --quiet --no-repro --out "$out/$name.json" > "$out/$name.log" 2>&1; then
        echo "M13 ok   $name ($(tail -1 "$out/$name.log"))"
    else
        echo "M13 FAIL $name"
        grep 'M13 FAIL' "$out/$name.log" | head -20
    fi
}
export -f run_one
export out
gate=0
gate_start=$SECONDS
xargs -P "${M13_JOBS:-$(nproc)}" -L1 bash -c 'run_one "$@"' _ < "$jobs" || gate=$?
gate_s=$((SECONDS - gate_start))
summary=0
node tests/m13/summary.mjs "$out" || summary=$?
codes+=("gate=$summary")
((failed |= summary)) || true

echo '==> M13 Worker leg (local workerd: journal, snapshots, cold open)'
worker=0
worker_start=$SECONDS
node tests/m13/gate.mjs --only d1,d1-sheet-order,held-cells,leftover-circ,leftover-circ-fresh,block-edges,collisions,fixture-dcf,spills,cycles,structural,generated --export "$out/worker.json"
python3 - "$out/worker.json" <<'PY'
import json, sys
hs = json.load(open(sys.argv[1]))
keep = [h for h in hs if h["family"] not in ("spills", "collisions", "cycles", "structural", "generated") or h["id"].split("/")[1].startswith("0")]
json.dump(keep, open(sys.argv[1], "w"))
PY
python3 -B tests/m13/worker.py "$out/worker.json" "${upgrade[@]}" || worker=$?
codes+=("worker=$worker")
((failed |= worker)) || true
echo "M13 time: build ${built} s, gate ${gate_s} s (wall, ${M13_JOBS:-$(nproc)} jobs), worker $((SECONDS - worker_start)) s, total $((SECONDS - start)) s"
echo "M13 exit codes: ${codes[*]}"
((failed == 0))
echo 'M13 gate OK'
