// Ceiling measurement driver (CHIS-176). Drives the measurement caller in local workerd or on Cloudflare
// staging and appends one JSON line per step to an output file. No cell contents are logged.
//
//   node bench/ceiling/driver.mjs ladder --target local|cf --shape S --sizes a,b,c [--edits 5] [--global 3]
//        [--cold 3] [--isolate 1] [--extra-edits 0] --out FILE
//   node bench/ceiling/driver.mjs percall --target local|cf --out FILE
import { spawn, execFileSync } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync, readdirSync, writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { randomBytes } from "node:crypto";
import { generate } from "./shapes.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const cmd = args[0];
const opt = (k, d) => { const i = args.indexOf("--" + k); return i < 0 ? d : args[i + 1]; };
const OUT = resolve(opt("out", "ceiling.jsonl"));
const TARGET = opt("target", "local");
const WORK = process.env.CEILING_WORK ?? join(process.env.HOME, ".capy/work/chis-176");
const BUILD = process.env.CEILING_BUILD ?? join(WORK, "mbuild");
const WORKERD = process.env.CEILING_WORKERD ?? join(process.env.HOME, "chiselkit-bench/tools/node_modules/.bin/workerd");
const WRANGLER = join(WORK, "deps/node_modules/.bin/wrangler");
const log = (o) => { const line = JSON.stringify({ at: new Date().toISOString(), target: TARGET, ...o }); appendFileSync(OUT, line + "\n"); console.log(line.slice(0, 400)); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---- targets
let base, key, child, port;
let localDir;
async function startLocal(reuse = false) {
  const dir = reuse && localDir ? localDir : mkdtempSync(join(tmpdir(), "ceiling-"));
  localDir = dir;
  port = 20000 + Math.floor(Math.random() * 20000);
  key = "local";
  for (const f of ["sheets.mjs", "engine.wasm"]) execFileSync("cp", [join(BUILD, "dist", f), dir]);
  for (const f of ["caller.mjs", "shapes.mjs"]) execFileSync("cp", [join(here, f), dir]);
  mkdirSync(join(dir, "state"), { recursive: true });
  writeFileSync(join(dir, "config.capnp"), "using W = import \"/workerd/workerd.capnp\";\nconst config :W.Config = (\n" +
    "  sockets = [(name = \"http\", address = \"127.0.0.1:" + port + "\", http = (), service = \"caller\")],\n  services = [\n" +
    "    (name = \"state\", disk = (writable = true)),\n" +
    "    (name = \"sheets\", worker = (compatibilityDate = \"2026-11-01\", modules = [(name = \"sheets.mjs\", esModule = embed \"sheets.mjs\"), (name = \"engine.wasm\", wasm = embed \"engine.wasm\")],\n" +
    "      bindings = [(name = \"WORKBOOKS\", durableObjectNamespace = \"WorkbookObject\")],\n" +
    "      durableObjectNamespaces = [(className = \"WorkbookObject\", uniqueKey = \"ceiling\", enableSql = true)],\n" +
    "      durableObjectStorage = (localDisk = \"state\"))),\n" +
    "    (name = \"caller\", worker = (compatibilityDate = \"2026-11-01\", modules = [(name = \"caller.mjs\", esModule = embed \"caller.mjs\"), (name = \"shapes.mjs\", esModule = embed \"shapes.mjs\")],\n" +
    "      bindings = [(name = \"SHEETS\", service = (name = \"sheets\", entrypoint = \"Sheets\")), (name = \"KEY\", text = \"local\")]))\n  ]\n);\n");
  child = spawn(WORKERD, ["serve", "config.capnp", "-d", "state=" + join(dir, "state")], { cwd: dir, stdio: ["ignore", "ignore", "pipe"] });
  child.stderr.on("data", () => {});
  base = "http://127.0.0.1:" + port + "/";
  for (let i = 0; i < 200; i++) { try { await fetch(base, { method: "POST", body: "{}" }); return; } catch { await sleep(100); } }
  throw new Error("workerd did not start");
}
function stopLocal() { if (child) { child.kill("SIGKILL"); child = undefined; } }
function rssMiB() { try { return Math.round(Number(execFileSync("ps", ["-o", "rss=", "-p", String(child.pid)], { encoding: "utf8" }).trim()) / 1024); } catch { return null; } }
async function restartLocal(reuse = true) { stopLocal(); await sleep(300); await startLocal(reuse); }

function cfInit() {
  const conf = JSON.parse(readFileSync(join(WORK, process.env.CEILING_CF ?? "cf.json"), "utf8"));
  base = conf.url; key = conf.key;
}
function redeploy() {
  const t = Date.now();
  execFileSync(WRANGLER, ["deploy", "-c", join(BUILD, "dist/wrangler.json"), "--var", "ROUND:" + randomBytes(6).toString("hex")], { stdio: ["ignore", "ignore", "pipe"], env: process.env, timeout: 180000 });
  return Date.now() - t;
}

async function post(body, timeoutMs = 400000) {
  const t = Date.now();
  try {
    const r = await fetch(base, { method: "POST", headers: { "x-ceiling-key": key, "content-type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(timeoutMs) });
    const text = await r.text();
    try { return JSON.parse(text); } catch { return { ok: false, code: "Http" + r.status, message: text.slice(0, 300), httpMs: Date.now() - t }; }
  } catch (error) { return { ok: false, code: "Transport", message: String(error).slice(0, 300), httpMs: Date.now() - t }; }
}
const call = async (wb, method, input) => { const r = await post({ op: "seq", wb, calls: [{ method, input }] }); return Array.isArray(r) ? (r[0] ?? { ok: false, code: "Empty" }) : { ok: false, code: r?.code ?? "Empty", message: r?.message ?? JSON.stringify(r).slice(0, 300) }; };
const diag = (wb, what) => post({ op: "diag", wb, what });
const newWb = () => "wb_" + randomBytes(16).toString("hex");
const mem = async (wb) => { const d = await diag(wb, "mem"); return { isolate: d.isolate, wasmMiB: d.wasmBytes ? +(d.wasmBytes / 1048576).toFixed(1) : null, rssMiB: TARGET === "local" ? rssMiB() : null, diagErr: d.error }; };

async function freshIsolate(reuse = true) {
  if (TARGET === "local") { const t = Date.now(); await restartLocal(reuse); return { restartMs: Date.now() - t }; }
  return { deployMs: redeploy() };
}

// ---- ladder: open, warm read, edits, cold opens, at each size
async function ladder() {
  const shape = opt("shape");
  const sizes = opt("sizes").split(",").map(Number);
  const E = Number(opt("edits", 5)), G = Number(opt("global", 3)), C = Number(opt("cold", 3)), I = Number(opt("isolate", 1));
  const extra = Number(opt("extra-edits", 0));
  if (TARGET === "local") await startLocal(); else cfInit();
  for (const size of sizes) {
    const facts = generate(shape, size).facts;
    const run = { shape, size, cells: facts.cells, formulas: facts.formulas };
    const fresh = await freshIsolate(false);
    const wb = newWb();
    const open = await post({ op: "gen", wb, shape, size, method: "open" });
    log({ ...run, step: "open", ...fresh, ms: open.ms, ok2: undefined, ok: open.ok, code: open.code, message: open.message, csvBytes: open.csvBytes, genMs: open.genMs, ...(await mem(wb)) });
    if (!open.ok) { if (open.code === "WorkbookTooLarge" || open.code === "ImportTooLarge") continue; break; }
    const r1 = await call(wb, "read", { ref: "A1:J10", limit: 100 });
    log({ ...run, step: "read-warm", ms: r1.ms, ok: r1.ok, code: r1.code, message: r1.message, ...(await mem(wb)) });
    let rid = 1, failed = false;
    const edit = async (kind, k) => {
      const ref = facts.edit[kind], v = parseFloat(facts.edit[kind + "Input"]) * (1 + 0.01 * (k + 1));
      const r = await call(wb, "apply", { requestId: rid++, edits: [{ ref, input: String(v) }], diffLimit: 1000 });
      log({ ...run, step: "edit-" + kind, k, ms: r.ms, ok: r.ok, code: r.code, message: r.message, counts: r.counts, truncated: r.truncated, jsonBytes: r.jsonBytes, ...(TARGET === "cf" ? await mem(wb) : {}) });
      if (!r.ok) failed = true;
    };
    for (let k = 0; k < E && !failed; k++) await edit("leaf", k);
    for (let k = 0; k < G && !failed; k++) await edit("global", k);
    for (let k = 0; k < extra && !failed; k++) await edit(k % 2 ? "global" : "leaf", 100 + k);
    log({ ...run, step: "mem-after-edits", ...(await mem(wb)) });
    const sql = await diag(wb, "sql");
    log({ ...run, step: "storage", sizes: sql.sizes, snapshotTx: sql.snapshotTx, head: sql.head, error: sql.error });
    for (let k = 0; k < C; k++) {
      await diag(wb, "evict");
      const r = await call(wb, "read", { ref: "A1:J10", limit: 100 });
      log({ ...run, step: "cold-session", k, ms: r.ms, ok: r.ok, code: r.code, message: r.message, ...(await mem(wb)) });
      if (!r.ok) break;
    }
    for (let k = 0; k < I; k++) {
      const before = (await diag(wb, "mem")).isolate;
      const f = await freshIsolate();
      if (TARGET === "cf") await sleep(30000);
      f.isolateBefore = before;
      const r = await call(wb, "read", { ref: "A1:J10", limit: 100 });
      log({ ...run, step: "cold-isolate", k, ...f, ms: r.ms, ok: r.ok, code: r.code, message: r.message, ...(await mem(wb)) });
      const e = await call(wb, "apply", { requestId: rid++, edits: [{ ref: facts.edit.leaf, input: facts.edit.leafInput }], diffLimit: 1000 });
      log({ ...run, step: "edit-after-cold", k, ms: e.ms, ok: e.ok, code: e.code, message: e.message });
    }
    if (failed) break;
  }
  stopLocal();
}

// ---- per-call walls (run against the build with the engine's per-call constants raised)
const reps = Number(opt("reps", 2));
async function openShape(shape, size) {
  const wb = newWb();
  const r = await post({ op: "gen", wb, shape, size, method: "open" });
  log({ step: "percall-open", shape, size, ms: r.ms, ok: r.ok, code: r.code, message: r.message, csvBytes: r.csvBytes, ...(await mem(wb)) });
  return r.ok ? wb : null;
}
async function reads() {
  const shape = opt("shape", "values"), size = Number(opt("size"));
  const ns = opt("ns").split(",").map(Number);
  const wb = await openShape(shape, size);
  if (!wb) return;
  for (const formulas of [false, true]) for (const n of ns) {
    const rows = Math.ceil(n / 12);
    for (let k = 0; k < reps; k++) {
      const r = await call(wb, "read", { ref: "A2:L" + (rows + 1), limit: rows * 12, ...(formulas ? { formulas: true } : {}) });
      log({ step: "read-n", shape, size, n: rows * 12, formulas, k, ms: r.ms, ok: r.ok, code: r.code, message: r.message, jsonBytes: r.jsonBytes, ...(await mem(wb)) });
      if (!r.ok) break;
    }
  }
}
async function applies() {
  const shape = opt("shape", "table"), size = Number(opt("size"));
  const ns = opt("ns").split(",").map(Number);
  const wb = await openShape(shape, size);
  if (!wb) return;
  let rid = 1;
  for (const limited of [true, false]) for (const n of ns) for (let k = 0; k < reps; k++) {
    const edits = [];
    for (let i = 0; i < n; i++) edits.push({ ref: "E" + (2 + i), input: String(3 + ((i + k + (limited ? 0 : 1)) % 40)) });
    const input = { requestId: rid++, edits, ...(limited ? { diffLimit: 1000 } : {}) };
    const r = await call(wb, "apply", input);
    log({ step: "apply-n", shape, size, n, diffLimit: limited ? 1000 : null, k, requestBytes: JSON.stringify(input).length, ms: r.ms, ok: r.ok, code: r.code, message: r.message, jsonBytes: r.jsonBytes, counts: r.counts, ...(await mem(wb)) });
    if (!r.ok) break;
  }
  const sql = await diag(wb, "sql");
  log({ step: "apply-storage", shape, size, sizes: sql.sizes });
}
async function changes() {
  const shape = opt("shape", "model"), size = Number(opt("size"));
  const kinds = opt("kinds", "leaf").split(","), steps = Number(opt("steps", 40));
  for (const kind of kinds) {
    const wb = await openShape(shape, size);
    if (!wb) return;
    const facts = generate(shape, size).facts;
    for (let s = 1; s <= steps; s++) {
      const ref = facts.edit[kind], v = parseFloat(facts.edit[kind + "Input"]) * (1 + 0.01 * s);
      const e = await call(wb, "apply", { requestId: s, edits: [{ ref, input: String(v) }], diffLimit: 1000 });
      const c = await call(wb, "changesSince", { tx: "0" });
      log({ step: "changes-since-0", shape, size, kind, edits: s, editMs: e.ms, editCells: e.counts?.cells, ms: c.ms, ok: c.ok, code: c.code, details: c.details, cells: c.cells, jsonBytes: c.jsonBytes, ...(await mem(wb)) });
      if (!e.ok) break;
    }
    const sql = await diag(wb, "sql");
    log({ step: "changes-storage", shape, size, kind, sizes: sql.sizes });
  }
}
async function dcf() {
  // Session F's 20 what-ifs on the benchmark DCF (mul/add steps as plain sets), changesSince(0) after each
  const bytes = readFileSync(opt("xlsx"));
  const steps = JSON.parse(readFileSync(opt("steps"), "utf8"));
  const wb = newWb();
  const o = (await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: bytes.toString("base64") } } }] }))[0];
  log({ step: "dcf-open", ms: o.ms, ok: o.ok, code: o.code, message: o.message });
  let rid = 1;
  for (const edits of steps) {
    const e = await call(wb, "apply", { requestId: rid, edits, diffLimit: 1000 });
    const c = await call(wb, "changesSince", { tx: "0" });
    log({ step: "dcf-changes-since-0", edits: rid, editMs: e.ms, editOk: e.ok, editCode: e.code, editCells: e.counts?.cells, ms: c.ms, ok: c.ok, code: c.code, details: c.details, txs: c.txs, cells: c.cells, jsonBytes: c.jsonBytes });
    rid++;
  }
}

async function digests() {
  // local only: the cost of five value digests of the open session, against a plain diag round trip
  for (const [shape, size] of opt("books").split(",").map((b) => b.split(":"))) {
    const wb = newWb();
    await post({ op: "gen", wb, shape, size: Number(size), method: "open" });
    const facts = generate(shape, Number(size)).facts;
    await call(wb, "read", { ref: "A1", limit: 1 });
    for (let k = 0; k < 3; k++) {
      const t0 = Date.now(); await diag(wb, "mem"); const t1 = Date.now(); await diag(wb, "digest"); const t2 = Date.now();
      log({ step: "digest-x5", shape, size: Number(size), cells: facts.cells, formulas: facts.formulas, k, ms: (t2 - t1) - (t1 - t0) });
    }
  }
}

// ---- CHIS-178's three claimed memory cliffs inside today's caps
async function fresh() { if (TARGET === "local") await restartLocal(false); }
async function cliffs() {
  const which = opt("which", "structure,trace,arrays").split(",");
  const step = async (wb, label, method, input) => {
    const r = await call(wb, method, input);
    log({ step: "cliff", label, ms: r.ms, ok: r.ok, code: r.code, message: r.message, jsonBytes: r.jsonBytes, counts: r.counts, ...(await mem(wb)) });
    return r;
  };
  if (which.includes("structure")) {
    const ops = [
      ["setFormat 10k cells", [{ op: "setFormat", ref: "D3:BK168", format: "#,##0.00" }]],
      ["insertRows at row 3", [{ op: "insertRows", ref: "3:3" }]],
      ["deleteRows row 3", [{ op: "deleteRows", ref: "3:3" }]],
      ["insertColumns at D", [{ op: "insertColumns", ref: "D:D" }]],
      ["deleteColumns D", [{ op: "deleteColumns", ref: "D:D" }]],
      ["addSheet", [{ op: "addSheet", name: "Extra" }]],
      ["addSheet+renameSheet", [{ op: "addSheet", name: "Extra" }, { op: "renameSheet", sheet: "Extra", name: "Extra2" }]],
      ["defineName", [{ op: "defineName", name: "Scale", scope: null, definition: "=Sheet1!$B$1" }]],
      ["defineName+deleteName", [{ op: "defineName", name: "Scale", scope: null, definition: "=Sheet1!$B$1" }, { op: "deleteName", name: "Scale", scope: null }]],
      ["setTimeZone", [{ op: "setTimeZone", timeZone: "America/Chicago" }]],
      ["addSheet+deleteSheet", [{ op: "addSheet", name: "Extra" }, { op: "deleteSheet", sheet: "Extra" }]],
    ];
    const only = opt("ops") ? opt("ops").split("|") : null;
    for (const [label, edits] of ops) {
      if (only && !only.includes(label)) continue;
      await fresh();
      const wb = newWb();
      const o = await post({ op: "gen", wb, shape: "caps", size: 0, method: "open" });
      log({ step: "cliff-open", label, ms: o.ms, ok: o.ok, code: o.code, csvBytes: o.csvBytes, facts: { cells: o.facts?.cells, formulas: o.facts?.formulas }, ...(await mem(wb)) });
      await step(wb, "leaf edit (control)", "apply", { requestId: 1, edits: [{ ref: "C3", input: "0.015" }], diffLimit: 1000 });
      await step(wb, label, "apply", { requestId: 2, edits, diffLimit: 1000 });
      if (label === "insertRows at row 3") await step(wb, "revertTo tx 0", "revertTo", { requestId: 3, tx: "0", diffLimit: 1000 });
      await step(wb, "leaf edit after (" + label + ")", "apply", { requestId: 4, edits: [{ ref: "C4", input: "0.012" }], diffLimit: 1000 });
    }
  }
  if (which.includes("trace")) {
    const bytes = readFileSync(opt("xlsx"));
    for (const [label, method, input] of [["verifyIntegrity", "verifyIntegrity", {}], ["describe 4000", "describe", { budget: 4000 }],
      ["traceCell shipment cost", "traceCell", { ref: "Shipments!L5" }], ["traceCell lane SUMIFS", "traceCell", { ref: "LaneSummary!C5" }],
      ["traceCell summary SUMIFS", "traceCell", { ref: "Summary!D5" }]]) {
    await fresh();
    const wb = newWb();
    const o = (await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: bytes.toString("base64") } } }] }))[0];
    log({ step: "cliff-open", label: "network.xlsx", ms: o.ms, ok: o.ok, code: o.code, message: o.message, ...(await mem(wb)) });
      await step(wb, label, method, input);
    }
    await fresh();
    const wb2 = newWb();
    const csv = "1\n2\n3\n4\n5\n" ;
    await post({ op: "seq", wb: wb2, calls: [{ method: "open", input: { format: "csv", bytes: { $bytes: csv } } }, { method: "apply", input: { requestId: 1, edits: [{ ref: "C1", input: "=SUM(A:A)" }] } }] });
    log({ step: "cliff-open", label: "5 rows + =SUM(A:A)", ...(await mem(wb2)) });
    await step(wb2, "traceCell =SUM(A:A)", "traceCell", { ref: "C1" });
    await step(wb2, "verifyIntegrity small", "verifyIntegrity", {});
  }
  if (which.includes("arrays")) {
    const data = "id,region,amount\n1,East,10\n2,West,20\n3,East,30\n4,North,40\n5,East,50\n";
    for (const f of opt("arrays") ? opt("arrays").split("|") : ['=FILTER(A:C,B:B="East")', "=UNIQUE(B:B)", "=SORT(A:C)", "=SORTBY(A:A,C:C,-1)", "=SUM(A2:A1048576*2)", '=FILTER(A2:C1048576,B2:B1048576="East")', "=UNIQUE(A2:A1048576)"]) {
      await fresh();
      const wb = newWb();
      const o = (await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "csv", bytes: { $bytes: data } } }] }))[0];
      const before = await mem(wb);
      const r = await call(wb, "apply", { requestId: 1, edits: [{ ref: "E1", input: f }], diffLimit: 100 });
      log({ step: "cliff", label: "array " + f, openOk: o.ok, wasmBefore: before.wasmMiB, ms: r.ms, ok: r.ok, code: r.code, message: r.message, ...(await mem(wb)) });
    }
  }
}

// ---- CHIS-177's measured items, through the real Worker (run against a build with today's caps)
async function fable() {
  const which = opt("which", "trace,acol,maxdyn,csv,fmt,spill").split(",");
  const step = async (wb, label, method, input) => {
    const r = await call(wb, method, input);
    log({ step: "fable", label, ms: r.ms, ok: r.ok, code: r.code, message: r.message, details: r.details, jsonBytes: r.jsonBytes, counts: r.counts, ...(await mem(wb)) });
    return r;
  };
  const neighbour = async () => {
    const nb = newWb();
    await post({ op: "gen", wb: nb, shape: "model", size: 50, method: "open" });
    await call(nb, "apply", { requestId: 1, edits: [{ ref: "C3", input: "0.011" }] });
    return nb;
  };
  const checkNeighbour = async (nb, label) => {
    const r = await call(nb, "read", { ref: "A1:C3", limit: 9 });
    log({ step: "fable-neighbour", label, ms: r.ms, ok: r.ok, code: r.code, ...(await mem(nb)) });
  };
  if (which.includes("trace")) {
    const bytes = readFileSync(opt("xlsx"));
    await fresh();
    const nb = await neighbour();
    log({ step: "fable-neighbour-before", ...(await mem(nb)) });
    const wb = newWb();
    const o = (await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: bytes.toString("base64") } } }] }))[0];
    log({ step: "fable-open", label: "network.xlsx", ms: o.ms, ok: o.ok, code: o.code, ...(await mem(wb)) });
    await step(wb, "traceCell Rates!C13 (typed input)", "traceCell", { ref: "Rates!C13" });
    await checkNeighbour(nb, "after traceCell");
    await step(wb, "read after trap", "read", { ref: "Rates!C13", limit: 1 });
    await step(wb, "traceCell Rates!C13 retry", "traceCell", { ref: "Rates!C13" });
  }
  if (which.includes("acol")) {
    await fresh();
    const nb = await neighbour();
    const wb = newWb();
    let csv = ""; for (let i = 1; i <= 5000; i++) csv += i + "\n";
    await call(wb, "open", { format: "csv", bytes: { $bytes: csv } });
    log({ step: "fable-open", label: "5,000 rows in A", ...(await mem(wb)) });
    await step(wb, "=A:A*2 in C1", "apply", { requestId: 1, edits: [{ ref: "C1", input: "=A:A*2" }], diffLimit: 100 });
    await checkNeighbour(nb, "after =A:A*2");
    await step(wb, "read after", "read", { ref: "A1:C3", limit: 9 });
  }
  if (which.includes("maxdyn")) {
    await fresh();
    const wb = newWb();
    await post({ op: "gen", wb, shape: "values", size: 8300, method: "open" });
    log({ step: "fable-open", label: "values 100k cells", ...(await mem(wb)) });
    await step(wb, "=MAX(A:A) in Q1", "apply", { requestId: 1, edits: [{ ref: "Q1", input: "=MAX(A:A)" }], diffLimit: 100 });
    for (let k = 0; k < 3; k++) await step(wb, "edit before dynamic formula", "apply", { requestId: 2 + k, edits: [{ ref: "E2", input: String(5 + k) }], diffLimit: 100 });
    await step(wb, "=INDEX(A1:A10,MATCH(5,B1:B10,0)) in Q2", "apply", { requestId: 10, edits: [{ ref: "Q2", input: "=INDEX(A1:A10,MATCH(5,B1:B10,0))" }], diffLimit: 100 });
    for (let k = 0; k < 3; k++) await step(wb, "edit after dynamic formula", "apply", { requestId: 11 + k, edits: [{ ref: "E2", input: String(9 + k) }], diffLimit: 100 });
  }
  if (which.includes("csv")) {
    await fresh();
    const nb = await neighbour();
    const wb = newWb();
    const row = Array(1000).fill("1").join(",") + "\n";
    const csv = row.repeat(1048);
    const r = await call(wb, "open", { format: "csv", bytes: { $bytes: csv } });
    log({ step: "fable", label: "open CSV 1,048,000 cells, " + csv.length + " B", ms: r.ms, ok: r.ok, code: r.code, message: r.message, details: r.details, ...(await mem(wb)) });
    await checkNeighbour(nb, "after big CSV");
  }
  if (which.includes("fmt")) {
    await fresh();
    const wb = newWb();
    await post({ op: "gen", wb, shape: "caps", size: 0, method: "open" });
    log({ step: "fable-open", label: "caps book", ...(await mem(wb)) });
    await step(wb, "setFormat one cell", "apply", { requestId: 1, edits: [{ op: "setFormat", ref: "B1", format: "0.00" }], diffLimit: 100 });
    await step(wb, "leaf edit after", "apply", { requestId: 2, edits: [{ ref: "C3", input: "0.013" }], diffLimit: 100 });
  }
  if (which.includes("spill")) {
    for (const variant of ["collide", "control-sheet-order"]) {
      await fresh();
      const wb = newWb();
      await call(wb, "create", {});
      const seq = variant === "collide"
        ? [["A1", "2"], ["A3", "=SEQUENCE(1,A1)"], ["C1", "=SEQUENCE(A1)"], ["A1", "3"]]
        : [["A1", "2"], ["C1", "=SEQUENCE(A1)"], ["A3", "=SEQUENCE(1,A1)"], ["A1", "3"]];
      let rid = 1;
      for (const [ref, input] of seq) await step(wb, variant + " " + ref + " " + input, "apply", { requestId: rid++, edits: [{ ref, input }] });
      const live = await post({ op: "seq", wb, calls: [{ method: "read", input: { ref: "A1:E5", limit: 25 } }, { method: "head", input: {} }] });
      log({ step: "fable-spill-live", variant, read: live[0]?.ok, head: live[1]?.ok });
      await diag(wb, "evict");
      await step(wb, variant + " read after cold open", "read", { ref: "A1:E5", limit: 25 });
      await step(wb, variant + " edit after cold open", "apply", { requestId: rid++, edits: [{ ref: "E5", input: "1" }] });
      await step(wb, variant + " head", "head", {});
    }
  }
}

// ---- Bryce's follow-ups (CHIS-176 §7): is UNIQUE(B:B) sticky across cold opens; do D2 formulas trap on .xlsx import
async function bryce() {
  const which = opt("which", "sticky,xlsx").split(",");
  const step = async (wb, label, method, input, extra = {}) => {
    const r = await call(wb, method, input);
    log({ step: "bryce", label, ...extra, ms: r.ms, ok: r.ok, code: r.code, message: r.message, details: r.details, tx: r.tx, jsonBytes: r.jsonBytes, counts: r.counts, ...(await mem(wb)) });
    return r;
  };
  const coldKinds = (opt("cold", "evict,evict,evictEngine,evictEngine,deploy")).split(",");
  const cold = async (wb, kind) => {
    const before = await mem(wb);
    let deployMs;
    if (kind === "deploy" && TARGET === "cf") { deployMs = redeploy(); await sleep(30000); }
    else if (kind === "deploy") await restartLocal(true);
    else await diag(wb, kind);
    return { cold: kind, isolateBefore: before.isolate, deployMs };
  };
  const reader = async (wb, label, rid, ref) => {
    const r = await step(wb, label + " read", "read", { ref, limit: 50, spills: true });
    await step(wb, label + " head", "head", {});
    await step(wb, label + " read again", "read", { ref, limit: 50 });
    await step(wb, label + " edit", "apply", { requestId: rid, edits: [{ ref: "A" + (20 + rid), input: String(rid) }], diffLimit: 100 });
    return r;
  };
  const data = "id,region,amount\n1,East,10\n2,West,20\n3,East,30\n4,North,40\n5,East,50\n";
  if (which.includes("sticky")) {
    for (const recovery of ["none", "clear", "revertTo"]) {
      const wb = newWb();
      await diag(wb, "evictEngine");
      await step(wb, recovery + ": open 5-row CSV", "open", { format: "csv", bytes: { $bytes: data } });
      await step(wb, recovery + ": E1 =UNIQUE(B:B)", "apply", { requestId: 1, edits: [{ ref: "E1", input: "=UNIQUE(B:B)" }], diffLimit: 100 });
      let rid = 2;
      const kinds = recovery === "none" ? coldKinds : ["evict"];
      for (const [k, kind] of kinds.entries()) { const c = await cold(wb, kind); await reader(wb, recovery + ": cold " + (k + 1) + " (" + kind + ")", rid++, "E1:E6"); log({ step: "bryce-cold", recovery, k: k + 1, ...c }); }
      if (recovery === "none") continue;
      if (recovery === "clear") await step(wb, "clear E1", "apply", { requestId: 50, edits: [{ ref: "E1", input: "" }], diffLimit: 100 });
      else await step(wb, "revertTo tx 0", "revertTo", { requestId: 50, tx: "0", diffLimit: 100 });
      rid = 51;
      for (const [k, kind] of ["evict", "evictEngine", "deploy"].entries()) { const c = await cold(wb, kind); await reader(wb, recovery + ": after recovery cold " + (k + 1) + " (" + kind + ")", rid++, "E1:E6"); log({ step: "bryce-cold", recovery: recovery + "-after", k: k + 1, ...c }); }
    }
  }
  if (which.includes("xlsx")) {
    const dir = opt("files");
    const only = opt("only") ? opt("only").split("|") : null;
    for (const file of readdirSync(dir).filter((f) => f.endsWith(".xlsx")).sort()) {
      if (only && !only.some((o) => file.startsWith(o + "."))) continue;
      const bytes = readFileSync(join(dir, file));
      const anchor = file.startsWith("acol.") ? "C1:C6" : "E1:G6";
      for (const n of [1, 2]) {
        const wb = newWb();
        await diag(wb, "evictEngine");
        const o = (await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: bytes.toString("base64") } } }] }));
        const r = Array.isArray(o) ? o[0] : o;
        log({ step: "bryce-xlsx", file, n, fileBytes: bytes.length, ms: r.ms ?? r.httpMs, ok: r.ok, code: r.code, message: r.message, details: r.details, ...(await mem(wb)) });
        if (!r.ok) continue;
        await reader(wb, file + " #" + n + " live", 1, anchor);
        await cold(wb, "evict");
        await reader(wb, file + " #" + n + " cold", 2, anchor);
      }
    }
  }
}

const main = { ladder, reads, applies, changes, dcf, digests, cliffs, fable, bryce }[cmd];
if (!main) { console.error("unknown command"); process.exit(2); }
if (cmd !== "ladder") { if (TARGET === "local") await startLocal(); else cfInit(); }
await main();
if (cmd !== "ladder") stopLocal();
