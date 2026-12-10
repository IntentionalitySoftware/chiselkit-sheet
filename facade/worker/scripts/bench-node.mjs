// Reference: the same wasm + book in plain Node (V8), no workerd, no MCP.
// node scripts/bench-node.mjs [n]
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
const g = (p) => fileURLToPath(new URL("../src/generated/" + p, import.meta.url));
const n = Number(process.argv[2] ?? 60);
let t = performance.now();
const mod = await import(g("engine_facade_wasm.js"));
const compiled = new WebAssembly.Module(readFileSync(g("engine_facade_wasm_bg.wasm")));
const compileMs = performance.now() - t;
t = performance.now(); mod.initSync({ module: compiled }); const instMs = performance.now() - t;
const book = readFileSync(g("book.txt"), "utf8"), spec = readFileSync(g("app.facade.txt"), "utf8");
t = performance.now(); let f = new mod.Facade(book, spec, Date.now(), 7); const loadMs = performance.now() - t;
const lat = { get_valuation: [], set_discount_rate: [], explain_valuation: [] };
const tools = JSON.parse(f.tools());
const ex = tools.find((x) => x.name === "explain_valuation");
const exArgs = {}; for (const [k, p] of Object.entries(ex.inputSchema.properties ?? {})) if (p.enum) exArgs[k] = p.enum.includes("value_per_share") ? "value_per_share" : p.enum[0];
for (let i = 0; i < n; i++) {
  for (const [name, a] of [["get_valuation", {}], ["set_discount_rate", { wacc_percent: 8 + (i % 2) }], ["explain_valuation", exArgs]]) {
    const s = performance.now(); const out = JSON.parse(f.call(name, JSON.stringify(a), Date.now(), i)); lat[name].push(performance.now() - s);
    if (!out.ok) throw new Error(name + " " + JSON.stringify(out));
  }
}
const j = f.journal();
t = performance.now(); f = mod.Facade.restore(book, spec, j); const restoreMs = performance.now() - t;
const pct = (xs, p) => { const s = [...xs].sort((a, b) => a - b); return +s[Math.min(s.length - 1, Math.ceil((p / 100) * s.length) - 1)].toFixed(3); };
console.log(JSON.stringify({ node: process.version, compileMs: +compileMs.toFixed(2), instantiateMs: +instMs.toFixed(2), loadMs: +loadMs.toFixed(2), restoreMs: +restoreMs.toFixed(2), journalDeltas: JSON.parse(j).length, journalBytes: j.length, perCallMs: Object.fromEntries(Object.entries(lat).map(([k, v]) => [k, { p50: pct(v, 50), p95: pct(v, 95) }])) }, null, 2));
