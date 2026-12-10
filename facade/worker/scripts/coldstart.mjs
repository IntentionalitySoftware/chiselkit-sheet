// Cold vs warm DO timing against a running wrangler dev. node scripts/coldstart.mjs [base] [n]
const BASE = process.argv[2] ?? "http://127.0.0.1:8787";
const N = Number(process.argv[3] ?? 30);
const body = JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "get_valuation", arguments: {} } });
const post = async (wb) => {
  const t = performance.now();
  const r = await fetch(`${BASE}/mcp/${wb}`, { method: "POST", headers: { "content-type": "application/json", accept: "application/json, text/event-stream" }, body });
  const j = await r.json();
  if (j.error || j.result?.isError) throw new Error(JSON.stringify(j));
  return performance.now() - t;
};
const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return +s[Math.min(s.length - 1, Math.ceil((p / 100) * s.length) - 1)].toFixed(2); };
const tag = Date.now().toString(36);
const first = await post(`cs-${tag}-first`);
const cold = [], warm = [];
for (let i = 0; i < N; i++) { const wb = `cs-${tag}-${i}`; cold.push(await post(wb)); warm.push(await post(wb)); }
console.log(JSON.stringify({ firstDoInProcessMs: +first.toFixed(2), newDoFirstCall: { n: N, p50: pct(cold, 50), p95: pct(cold, 95) }, sameDoSecondCall: { n: N, p50: pct(warm, 50), p95: pct(warm, 95) } }));
