#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export CARGO_TARGET_DIR="$PWD/target"

checker=everystate
if [[ ${1:-} != tlc && "$(everystate -version 2>/dev/null || true)" != 'everystate 0.4.9' ]]; then
    prefix="$PWD/target/m7-tools"
    checker="$prefix/node_modules/.bin/everystate"
    if [[ "$("$checker" -version 2>/dev/null || true)" != 'everystate 0.4.9' ]]; then
        npm install --no-audit --no-fund --prefix "$prefix" everystate@0.4.9
    fi
fi
spec=spec/Workbook.tla
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

case "${1:-}" in
    as-built)
        "$checker" -config spec/Workbook.cfg "$spec"
        ;;
    model)
        echo '==> Candidate receipt protocol (all M7 properties)'
        "$checker" -json -config spec/Receipt.cfg "$spec"
        echo '==> Historical M6 durability, including duplicate histories (not an exactly-once check)'
        "$checker" -json -config spec/M6Durability.cfg "$spec"
        ;;
    controls)
        python3 -Bu tests/m7/controls.py "$checker"
        python3 -B tests/m7/session_controls.py
        ;;
    candidate)
        scripts/m7-session.sh --build
        rc=0
        for kind in do cli; do
            if python3 -Bu tests/m7/session.py --kind "$kind" "$tmp"; then
                "$checker" conform -trace "$tmp/$kind.jsonl" -config spec/Receipt.cfg "$spec" || rc=1
            else
                rc=1
            fi
            python3 -Bu tests/m7/session.py --retry-regression "$kind" || rc=1
            python3 -Bu tests/m7/session_policy.py "$kind" || rc=1
        done
        python3 -Bu tests/m7/session.py --contention || rc=1
        python3 -Bu tests/m7/session_atomic.py || rc=1
        python3 -Bu tests/m7/session_eviction.py "$checker" || rc=1
        python3 -Bu tests/m7/session_fault.py "$checker" || rc=1
        python3 -Bu tests/m7/session_trace_lines.py || rc=1
        exit "$rc"
        ;;
    tlc)
        url=https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar
        curl --fail --silent --show-error --location "$url" -o "$tmp/tla2tools.jar"
        echo "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88  $tmp/tla2tools.jar" | sha256sum -c -
        tlc=(java -XX:+UseParallelGC -Xmx1g -cp "$tmp/tla2tools.jar" tlc2.TLC
             -workers 2 -lncheck final -metadir "$tmp/states")
        rc=0
        "${tlc[@]}" -config spec/Workbook.cfg "$spec" >"$tmp/baseline" || rc=$?
        if [[ $rc != 12 ]] || ! grep -q 'Invariant ExactlyOnceApply is violated' "$tmp/baseline"; then
            cat "$tmp/baseline"; exit 1
        fi
        echo 'TLC reproduced the historical ExactlyOnceApply violation'
        "${tlc[@]}" -config spec/Receipt.cfg "$spec"
        ;;
    *) echo "usage: $0 {as-built|model|controls|candidate|tlc}" >&2; exit 2 ;;
esac
