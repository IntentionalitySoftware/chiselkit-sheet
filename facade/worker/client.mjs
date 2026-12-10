#!/usr/bin/env node
// Scripted MCP client for the facade worker.
// node client.mjs [--base http://127.0.0.1:8787] [--wb demo] [--phase full|verify] [--n 60] [--out out]
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { McpError } from "@modelcontextprotocol/sdk/types.js";
import { mkdirSync, readFileSync, writeFileSync, appendFileSync } from "node:fs";
import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";

const argv = process.argv.slice(2);
const opt = (k, d) => { const i = argv.indexOf("--" + k); return i >= 0 ? argv[i + 1] : d; };
const BASE = opt("base", "http://127.0.0.1:8787");
const WB = opt("wb", "demo-" + Date.now().toString(36));
const PHASE = opt("phase", "full");
const N = Number(opt("n", "60"));
const OUT = opt("out", "out");
const URL_OVERRIDE = opt("url", null);
const NOADMIN = argv.includes("--noadmin");
mkdirSync(OUT, { recursive: true });
const TRANSCRIPT = join(OUT, `transcript-${PHASE}.md`);
const STATE = join(OUT, `state-${WB}.json`);
writeFileSync(TRANSCRIPT, `# MCP session transcript (${PHASE}) workbook=${WB} url=${BASE}/mcp/${WB} at ${new Date().toISOString()}\n\n`);
const log = (s) => { appendFileSync(TRANSCRIPT, s + "\n"); console.log(s); };
const clip = (o, n = 2500) => { const s = typeof o === "string" ? o : JSON.stringify(o, null, 1); return s.length > n ? s.slice(0, n) + ` …[+${s.length - n} chars]` : s; };

let failures = 0;
const check = (cond, msg) => { log((cond ? "  PASS " : "  FAIL ") + msg); if (!cond) failures++; };

let lastServerTiming = null;
const timedFetch = async (url, init) => { const r = await fetch(url, init); lastServerTiming = r.headers.get("server-timing"); return r; };

async function connect() {
  const client = new Client({ name: "facade-scripted-client", version: "0.0.1" });
  const transport = new StreamableHTTPClientTransport(new URL(URL_OVERRIDE ?? `${BASE}/mcp/${WB}`), { fetch: timedFetch });
  await client.connect(transport);
  return client;
}

async function call(client, name, args, { quiet = false } = {}) {
  const t = performance.now();
  try {
    const res = await client.callTool({ name, arguments: args });
    const ms = performance.now() - t;
    if (!quiet) log(`\n→ tools/call ${name} ${JSON.stringify(args)}\n← (${ms.toFixed(1)} ms, ${lastServerTiming}) isError=${!!res.isError}\n\`\`\`json\n${clip({ content: res.content, structuredContent: res.structuredContent })}\n\`\`\``);
    return { res, ms };
  } catch (e) {
    const ms = performance.now() - t;
    if (!quiet) log(`\n→ tools/call ${name} ${JSON.stringify(args)}\n← (${ms.toFixed(1)} ms) JSON-RPC error code=${e.code} message=${JSON.stringify(e.message)}`);
    return { err: e, ms };
  }
}

function sample(schema) {
  if (!schema || typeof schema !== "object") return null;
  if ("default" in schema) return schema.default;
  if (schema.const !== undefined) return schema.const;
  if (Array.isArray(schema.enum)) return schema.enum[0];
  const t = Array.isArray(schema.type) ? schema.type[0] : schema.type;
  if (t === "object" || schema.properties) {
    const o = {};
    for (const k of schema.required ?? []) o[k] = sample(schema.properties?.[k]);
    return o;
  }
  if (t === "array") { const n = schema.minItems ?? 1; return Array.from({ length: n }, () => sample(schema.items)); }
  if (t === "number" || t === "integer") {
    const lo = schema.minimum ?? schema.exclusiveMinimum ?? 0, hi = schema.maximum ?? schema.exclusiveMaximum ?? lo + 1;
    const v = (lo + hi) / 2; return t === "integer" ? Math.round(v) : v;
  }
  if (t === "boolean") return true;
  if (t === "string") return "x";
  return null;
}

const KNOWN = {
  revenue_growth: [0.11, 0.09, 0.07, 0.05, 0.04],
  terminal_growth: 0.02,
  ebit_margin: [0.19, 0.2, 0.21, 0.22, 0.22],
  tax_rate: 0.24,
  wacc_percent: 8.5,
};
function argsFor(tool) {
  const s = tool.inputSchema;
  const a = sample(s) ?? {};
  for (const [k, v] of Object.entries(KNOWN)) if (s.properties && k in s.properties) a[k] = v;
  for (const [k, p] of Object.entries(s.properties ?? {})) {
    if (Array.isArray(p.enum) && p.enum.includes("value_per_share")) a[k] = "value_per_share";
    if (p.type === "array" && p.items?.enum?.includes?.("value_per_share")) a[k] = ["value_per_share"];
  }
  return a;
}

const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.ceil((p / 100) * s.length) - 1)]; };
const summary = (xs) => ({ n: xs.length, p50: +pct(xs, 50).toFixed(2), p95: +pct(xs, 95).toFixed(2), max: +Math.max(...xs).toFixed(2), mean: +(xs.reduce((a, b) => a + b, 0) / xs.length).toFixed(2) });
const serverDur = () => { const m = /dur=([0-9.]+)/.exec(lastServerTiming ?? ""); return m ? Number(m[1]) : NaN; };

const EXPECTED = ["explain_valuation", "get_valuation", "set_discount_rate", "set_growth_assumptions", "set_margin_assumptions"];
const RAW = ["set_cell", "apply_batch", "get_cell", "cell_value"];

async function full() {
  const measures = {};
  let t = performance.now();
  const client = await connect();
  measures.connectMs = +(performance.now() - t).toFixed(2);
  log(`connected: server=${JSON.stringify(client.getServerVersion())} caps=${JSON.stringify(client.getServerCapabilities())} (${measures.connectMs} ms, first contact incl. DO cold start)`);

  t = performance.now();
  const { tools } = await client.listTools();
  log(`\n→ tools/list (${(performance.now() - t).toFixed(1)} ms)\n← ${tools.length} tools: ${tools.map((x) => x.name).join(", ")}`);
  writeFileSync(join(OUT, "tools-list.json"), JSON.stringify({ tools }, null, 2));
  const names = tools.map((x) => x.name).sort();
  check(isDeepStrictEqual(names, EXPECTED), `tool set is exactly the 5 domain tools: ${names.join(",")}`);
  for (const r of RAW) check(!names.includes(r), `raw tool ${r} absent from tools/list`);
  check(tools.every((x) => x.inputSchema?.type === "object"), "every tool has an object inputSchema");

  log("\n## Domain tools");
  const byName = Object.fromEntries(tools.map((x) => [x.name, x]));
  const before = await call(client, "get_valuation", argsFor(byName.get_valuation));
  check(before.res && !before.res.isError && before.res.structuredContent, "get_valuation ok with structuredContent");
  for (const name of ["set_growth_assumptions", "set_margin_assumptions", "set_discount_rate", "explain_valuation"]) {
    const r = await call(client, name, argsFor(byName[name]));
    check(r.res && !r.res.isError, `${name} ok`);
  }
  const after = await call(client, "get_valuation", {});
  check(!isDeepStrictEqual(before.res?.structuredContent, after.res?.structuredContent), "valuation changed after the updates");

  log("\n## Raw mutation must be impossible");
  const rawArgs = { set_cell: { sheet: "Assumptions", cell: "C12", value: 0.5 }, apply_batch: { edits: [{ op: "set", sheet_id: 2, row: 12, col: 3, input: "0.5" }] }, get_cell: { ref: "Assumptions!C12" }, cell_value: { ref: "Valuation!C10" } };
  for (const r of RAW) {
    const x = await call(client, r, rawArgs[r]);
    check(x.err instanceof McpError && x.err.code === -32602 && /Unknown tool/.test(x.err.message), `${r} rejected with JSON-RPC -32602 Unknown tool`);
  }
  const smuggle = await call(client, "set_discount_rate", { wacc_percent: 9, ref: "Assumptions!C12", cell: "C12", formula: "=1" });
  check(!!smuggle.res?.isError || !!smuggle.err, "extra properties (ref/cell/formula) on a domain tool are rejected");

  log("\n## Validation");
  const hi = await call(client, "set_discount_rate", { wacc_percent: 95 });
  check(hi.res?.isError === true, "set_discount_rate wacc_percent=95 (out of range) -> isError");
  const lo = await call(client, "set_discount_rate", { wacc_percent: 0.5 });
  check(lo.res?.isError === true, "set_discount_rate wacc_percent=0.5 (out of range) -> isError");
  const ty = await call(client, "set_discount_rate", { wacc_percent: "nine" });
  check(ty.res?.isError === true, "set_discount_rate wacc_percent=\"nine\" -> isError");
  const miss = await call(client, "set_discount_rate", {});
  check(miss.res?.isError === true, "set_discount_rate missing required -> isError");
  await call(client, "set_discount_rate", { wacc_percent: 5.5 });
  const cv = await call(client, "set_growth_assumptions", { terminal_growth: 0.05 });
  check(cv.res?.isError === true && /constraint/.test(cv.res.content?.[0]?.text ?? ""), "terminal_growth 0.05 with WACC 5.5% -> constraint_violation");
  const v0 = (await call(client, "get_valuation", {})).res?.structuredContent;
  await call(client, "set_discount_rate", { wacc_percent: 8.5 });
  const v1 = (await call(client, "get_valuation", {})).res?.structuredContent;
  check(!isDeepStrictEqual(v0, v1), "valuation moved after WACC 5.5 -> 8.5 (rejected constraint left state unchanged before)");

  log(`\n## Latency (${N} calls each)`);
  const lat = { get_valuation: [], set_discount_rate: [], explain_valuation: [] }, srv = { get_valuation: [], set_discount_rate: [], explain_valuation: [] };
  for (let i = 0; i < N; i++) {
    let r = await call(client, "get_valuation", {}, { quiet: true }); lat.get_valuation.push(r.ms); srv.get_valuation.push(serverDur());
    r = await call(client, "set_discount_rate", { wacc_percent: 8 + (i % 2) }, { quiet: true }); lat.set_discount_rate.push(r.ms); srv.set_discount_rate.push(serverDur());
    r = await call(client, "explain_valuation", argsFor(byName.explain_valuation), { quiet: true }); lat.explain_valuation.push(r.ms); srv.explain_valuation.push(serverDur());
  }
  measures.latencyClientMs = Object.fromEntries(Object.entries(lat).map(([k, v]) => [k, summary(v)]));
  measures.latencyDoMs = Object.fromEntries(Object.entries(srv).map(([k, v]) => [k, summary(v)]));
  log("client round-trip ms: " + JSON.stringify(measures.latencyClientMs));
  log("in-DO handler ms (server-timing): " + JSON.stringify(measures.latencyDoMs));

  await call(client, "set_discount_rate", { wacc_percent: 8.25 });
  const final = (await call(client, "get_valuation", {})).res?.structuredContent;
  writeFileSync(STATE, JSON.stringify(final, null, 2));
  log(`saved expected state -> ${STATE}`);

  if (NOADMIN) { await client.close(); writeFileSync(join(OUT, `measure-${WB}.json`), JSON.stringify(measures, null, 2)); return; }
  log("\n## Evict DO and restore from journal");
  const stats0 = await (await fetch(`${BASE}/admin/${WB}/stats`)).json();
  log("stats before evict: " + JSON.stringify(stats0));
  const ev = await (await fetch(`${BASE}/admin/${WB}/evict`, { method: "POST" })).json();
  log("evict: " + JSON.stringify(ev));
  t = performance.now();
  const restored = await call(client, "get_valuation", {});
  measures.firstCallAfterEvictMs = +(performance.now() - t).toFixed(2);
  const stats1 = await (await fetch(`${BASE}/admin/${WB}/stats`)).json();
  log("stats after evict: " + JSON.stringify(stats1));
  measures.restoreStats = stats1;
  measures.freshStats = stats0;
  check(stats1.restored === true && stats1.restoredDeltas === stats0.journalRows, `DO restored from ${stats1.restoredDeltas} journal rows`);
  check(isDeepStrictEqual(restored.res?.structuredContent, final), "get_valuation after evict+restore equals pre-evict state");
  await client.close();
  writeFileSync(join(OUT, `measure-${WB}.json`), JSON.stringify(measures, null, 2));
}

async function verify() {
  const expected = JSON.parse(readFileSync(STATE, "utf8"));
  const t = performance.now();
  const client = await connect();
  const connectMs = performance.now() - t;
  const r = await call(client, "get_valuation", {});
  const stats = await (await fetch(`${BASE}/admin/${WB}/stats`)).json();
  log(`connect after restart ${connectMs.toFixed(1)} ms; stats: ${JSON.stringify(stats)}`);
  check(stats.restored === true, `DO restored from journal after wrangler restart (${stats.restoredDeltas} deltas)`);
  check(isDeepStrictEqual(r.res?.structuredContent, expected), "get_valuation after wrangler restart equals saved state");
  await client.close();
}

async function sessionScope() {
  const a = await connect();
  await call(a, "set_discount_rate", { wacc_percent: 12 });
  const va = (await call(a, "get_valuation", {})).res?.structuredContent;
  const b = await connect();
  const vb = (await call(b, "get_valuation", {})).res?.structuredContent;
  log(`session A id=${a.transport?.sessionId ?? "-"}  session B id=${b.transport?.sessionId ?? "-"}`);
  log(`second session sees first session's WACC=12 state: ${isDeepStrictEqual(va, vb)}`);
  await a.close(); await b.close();
}

try {
  if (PHASE === "session-scope") await sessionScope(); else if (PHASE === "verify") await verify(); else await full();
} catch (e) {
  failures++;
  log("FATAL " + (e?.stack ?? e));
}
log(`\nRESULT: ${failures === 0 ? "ALL PASS" : failures + " FAILURE(S)"} (workbook ${WB})`);
process.exit(failures === 0 ? 0 : 1);
