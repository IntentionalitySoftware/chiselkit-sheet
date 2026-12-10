#!/usr/bin/env bash
# End-to-end demo: prepare, wrangler dev, scripted client, inspector CLI, restart + journal restore, sizes.
# Usage: ./run-demo.sh [N]   (from facade/worker/). Writes everything under out/.
set -uo pipefail
cd "$(dirname "$0")"
N=${1:-60}
PORT=${PORT:-8787}
BASE=http://127.0.0.1:$PORT
WB=demo-$(date +%s)
mkdir -p out
node scripts/prepare.mjs ${PREPARE_ARGS:-} | tee out/prepare.log || exit 1
WPID=
start() {
  local t0=$(date +%s%N)
  npx wrangler dev --port $PORT --ip 127.0.0.1 >"out/wrangler-$1.log" 2>&1 &
  WPID=$!
  until curl -sf $BASE/ >/dev/null; do sleep 0.05; done
  local t1=$(date +%s%N)
  local t2s=$(date +%s%N)
  curl -s -X POST $BASE/mcp/cold-$1-$RANDOM -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' -o /dev/null -w '%{http_code}' >/dev/null
  local t2=$(date +%s%N)
  curl -s -X POST $BASE/mcp/cold2-$1-$RANDOM -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' -o /dev/null
  local t3=$(date +%s%N)
  echo "{\"phase\":\"$1\",\"wranglerReadyMs\":$(( (t1-t0)/1000000 )),\"firstDoToolsListMs\":$(( (t2-t2s)/1000000 )),\"secondNewDoToolsListMs\":$(( (t3-t2)/1000000 ))}" | tee -a out/coldstart.jsonl
}
stop() { [ -n "$WPID" ] && kill $WPID 2>/dev/null; pkill -f "wrangler dev --port $PORT" 2>/dev/null; pkill -f "workerd serve" 2>/dev/null; sleep 1; }
trap stop EXIT
stop
start first
node client.mjs --base $BASE --wb $WB --n $N --phase full; R1=$?
npx @modelcontextprotocol/inspector --cli $BASE/mcp/$WB --transport http --method tools/list > out/inspector-tools-list.json 2> out/inspector.err; echo "inspector exit $?"
npx @modelcontextprotocol/inspector --cli $BASE/mcp/$WB --transport http --method tools/call --tool-name set_cell --tool-arg cell=C12 --tool-arg value=1 > out/inspector-set-cell.txt 2>&1; echo "inspector set_cell exit $?"
stop
start restart
node client.mjs --base $BASE --wb $WB --phase verify; R2=$?
stop
npx wrangler deploy --dry-run --outdir dist > out/dry-run.log 2>&1; echo "dry-run exit $?"; grep -iE "upload|gzip|total" out/dry-run.log
node scripts/sizes.mjs dist/*.js dist/*.wasm src/generated/engine_facade_wasm_bg.wasm src/generated/engine_facade_wasm.js src/generated/book.txt src/generated/app.facade.txt | tee out/sizes.json
echo "client full=$R1 verify=$R2"
exit $(( R1 + R2 ))
