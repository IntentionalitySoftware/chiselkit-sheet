// Local cross-check in Node (same V8 family as workerd): one fresh process per sample.
// node --expose-gc local.mjs <dist/tier dir> <books dir> <workbook> [edits]
// Prints JSON: compile/instantiate/open/replay/edit timings, wasm memory and V8 heap.
import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import v8 from "node:v8";

const [dir, books, which, nEdits = "300"] = process.argv.slice(2);
const now = () => performance.now();
const heap = () => { globalThis.gc?.(); const h = v8.getHeapStatistics(); return { used: h.used_heap_size, total: h.total_heap_size, external: h.external_memory, malloced: h.malloced_memory }; };
const out = { which };
const bytes = readFileSync(dir + "/engine.wasm");
out.heap0 = heap();
let t = now();
const module = new WebAssembly.Module(bytes);
out.compileMs = now() - t;
t = now();
const api = new WebAssembly.Instance(module, {}).exports;
out.instantiateMs = now() - t;
out.wasmAfterInstantiate = api.memory.buffer.byteLength;
out.heapAfterInstantiate = heap(); out.rssAfterInstantiate = process.memoryUsage().rss;
const enc = new TextEncoder(), dec = new TextDecoder();
function call(req, file) {
  const json = enc.encode(typeof req === "string" ? req : JSON.stringify(req));
  const len = file?.length ?? 0;
  const ptr = api.ck_alloc(json.length + len) >>> 0;
  const view = new Uint8Array(api.memory.buffer);
  view.set(json, ptr); if (file) view.set(file, ptr + json.length);
  const size = api.ck_session(ptr, json.length, len) >>> 0;
  const raw = new Uint8Array(api.memory.buffer, api.ck_out_ptr() >>> 0, size).slice();
  if (raw[0] === 0x50) return raw;
  const r = JSON.parse(dec.decode(raw));
  if (!("ok" in r)) throw new Error("engine " + r.error);
  return r.ok;
}
const H = { clock_ms: "1765700000000", seed: "42" };
let open, edits; const deltas = [];
t = now();
if (which === "small") {
  open = call({ op: "create", ...H });
  deltas.push(call({ op: "apply", handle: open.handle, ...H, edits: JSON.parse(readFileSync(books + "/small.json", "utf8")) }).delta);
  edits = (i) => [{ ref: "B" + (2 + (i % 9)), input: String(1 + (i % 40)) }];
} else if (which === "table") {
  const file = readFileSync(books + "/table10k.csv");
  open = call({ op: "open", format: "csv", ...H }, file);
  deltas.push(call({ op: "apply", handle: open.handle, ...H, edits: ["F", "I", "J"].map((c) => ({ ref: c + "1003", input: `=SUM(${c}2:${c}1001)` })) }).delta);
  edits = (i) => [{ ref: "F" + (2 + ((i * 37) % 1000)), input: String(1 + (i % 300)) }];
} else if (which === "dcf") {
  const file = readFileSync(books + "/dcf-flat.csv");
  open = call({ op: "open", format: "csv", ...H }, file);
  edits = (i) => [{ ref: "B" + (4 + ((i * 37) % 1000)), input: String(500000 + i * 1000) }];
} else if (which === "dcfx") {
  const file = readFileSync(books + "/dcf.xlsx");
  open = call({ op: "open", ...H }, file);
  edits = (i) => [{ ref: "Projects!B" + (4 + ((i * 37) % 1000)), input: String(500000 + i * 1000) }];
}
out.openMs = now() - t;
out.wasmAfterOpen = api.memory.buffer.byteLength;
out.heapAfterOpen = heap(); out.rssAfterOpen = process.memoryUsage().rss;
const handle = open.handle;
const editMs = []; let checkpoint, cpAt = 0;
for (let i = 0; i < Number(nEdits); i++) {
  t = now();
  const r = call({ op: "apply", handle, ...H, edits: edits(i) });
  call({ op: "digest", handle });
  editMs.push(now() - t);
  deltas.push(r.delta);
  if (deltas.length % 64 === 0) { checkpoint = call({ op: "checkpoint", handle, ...H }); cpAt = deltas.length; }
}
const q = (a, p) => { const s = [...a].sort((x, y) => x - y); return s[Math.min(s.length - 1, Math.floor(p * s.length))]; };
out.edits = editMs.length; out.editP50 = q(editMs, 0.5); out.editP95 = q(editMs, 0.95);
out.wasmAfterEdits = api.memory.buffer.byteLength;
// Cold open on a second handle: the M10 restore of base + snapshot + the deltas after it.
const base = open.base;
const file = which === "small" ? undefined : readFileSync(books + "/" + { table: "table10k.csv", dcf: "dcf-flat.csv", dcfx: "dcf.xlsx" }[which]);
t = now();
const restored = call({ op: "restore", base, deltas: [], checkpoint: checkpoint ?? null }, file);
const prefix = '{"op":"replay","handle":' + JSON.stringify(restored.handle) + ',"delta":';
for (const d of deltas.slice(cpAt)) call(prefix + JSON.stringify(d) + "}");
call({ op: "read", handle: restored.handle, ref: "A1", limit: 1, formulas: false });
out.coldOpenMs = now() - t; out.replayed = deltas.length - cpAt; out.checkpointBytes = checkpoint?.length ?? 0;
out.wasmEnd = api.memory.buffer.byteLength;
// What a snapshot at the head would give: restore only, no replays.
{ const head = call({ op: "checkpoint", handle, ...H }); call({ op: "close", handle: restored.handle });
  t = now(); const r2 = call({ op: "restore", base, deltas: [], checkpoint: head }, file);
  call({ op: "read", handle: r2.handle, ref: "A1", limit: 1, formulas: false });
  out.coldOpenFromHeadMs = now() - t; out.headCheckpointBytes = head.length; call({ op: "close", handle: r2.handle }); }
// The same load again in this (now warm) instance: openMs minus this is first-touch cost (lazy tier-up, page faults).
t = now();
const again = which === "small" ? call({ op: "create", ...H }) : call(which === "dcfx" ? { op: "open", ...H } : { op: "open", format: "csv", ...H }, file);
if (which === "small") call({ op: "apply", handle: again.handle, ...H, edits: JSON.parse(readFileSync(books + "/small.json", "utf8")) });
if (which === "table") call({ op: "apply", handle: again.handle, ...H, edits: ["F", "I", "J"].map((c) => ({ ref: c + "1003", input: `=SUM(${c}2:${c}1001)` })) });
out.openWarmMs = now() - t;
out.rssEnd = process.memoryUsage().rss; out.rssAfterInstantiate = out.rssAfterInstantiate; console.log(JSON.stringify(out));
