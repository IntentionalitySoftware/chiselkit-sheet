#!/usr/bin/env node
// sheet: a shell front end to the ChiselKit Sheet engine (sheets/worker, M12) running in local workerd.
// One background workerd per SHEET_HOME holds the workbook between calls; every command is one RPC.
import { spawn } from "node:child_process";
import { closeSync, copyFileSync, existsSync, mkdirSync, openSync, readFileSync, writeFileSync, appendFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const KIT = resolve(HERE, "..");
const HOME = process.env.SHEET_HOME;
const HOST = { load: { clock_ms: "1704067200000", seed: "73" }, edit: { clock_ms: "1740787200000", seed: "227" } };

const HELP = `sheet: drive the ChiselKit Sheet engine from the shell. The workbook persists between calls.

  sheet import FILE.xlsx            load a workbook (replaces any loaded one); also FILE.csv as a one-sheet book
  sheet info                        tabs, defined names, cell and formula counts, current tx
  sheet describe [BUDGET]           compact catalogue of the model (tabs, names, labelled inputs/outputs, tables, formula templates); BUDGET is a byte limit, default 4000
  sheet read REF [--formulas] [--display] [--at TX] [--json]
                                    values of a range, e.g. "Model!B2:H20" or a defined name; --formulas adds the formula text;
                                    --at TX reads the workbook as it was after transaction TX (0 = as imported)
  sheet apply REF=INPUT ... [--diff N] [--json]
                                    one atomic transaction of edits; INPUT is a number, text, or a formula starting with =
                                    e.g.  sheet apply 'Assumptions!H5=112.5' 'Model!C9==B9*2'
  sheet apply --file edits.json     edits as JSON [{"ref":"A1","input":"5"}, ...] (also structural entries, see sheet raw)
  sheet trace REF [--max N|--all]   what a single cell depends on, transitively (nearest first; default first 120 cells), with values and formulas
  sheet changes TX [--inputs] [--all]
                                    everything that changed after transaction TX, up to now, one block per transaction;
                                    --inputs lists only typed-in cells (no formulas), --all removes the 40-cells-per-transaction cap
  sheet last-edited REF [--since TX]
                                    which transaction last set each cell in a range; --since TX lists only cells set after TX (0 = after import)
  sheet verify                      integrity flags (possible hardcoded overrides, orphans, cycles)
  sheet import-csv FILE.csv REF     write a CSV into the loaded book with its top-left cell at REF, e.g. Transactions!A1
  sheet revert TX                   restore the workbook as it was at transaction TX (history kept)
  sheet export OUT.xlsx [--at TX]   write the current workbook (or its state after transaction TX) as .xlsx, formulas and calculated values
  sheet raw METHOD '{json}'         call any engine method with a JSON input (see the contract in kit/engine/contract.json)
  sheet stop                        stop the background engine (the loaded workbook is kept on disk)

Limits of the engine: 100,000 populated cells, 25,000 formula cells and 50 tabs per workbook; 500 edits per apply; 10,000 cells per read.
Refs are A1 style with an optional tab prefix (Sheet!A1, 'My Tab'!B2:C9) or a defined name. Row and column numbers are 1-based.
Add --json to any command for the engine's raw answer. Numbers are printed at full precision.
`;

process.stdout.on("error", () => process.exit(0));
const out = (text) => process.stdout.write(text + "\n");
function die(message, code = 1) { process.stderr.write("sheet: " + message + "\n"); process.exit(code); }

// ---------------------------------------------------------------- number and cell helpers
function hexToNumber(hex) {
  const buf = Buffer.from(hex, "hex");
  return buf.readDoubleBE(0);
}
function numStr(n) { return Object.is(n, -0) ? "0" : String(n); }
function cellText(v) {
  switch (v[0]) {
    case "blank": return "";
    case "number": return numStr(hexToNumber(v[1]));
    case "boolean": return v[1] ? "TRUE" : "FALSE";
    case "text": return v[1];
    case "error": return v[1];
    default: return JSON.stringify(v);
  }
}
function colName(c) { let s = ""; for (; c > 0; c = Math.floor((c - 1) / 26)) s = String.fromCharCode(65 + ((c - 1) % 26)) + s; return s; }
function colNumber(s) { let n = 0; for (const ch of s) n = n * 26 + ch.charCodeAt(0) - 64; return n; }
function quoteSheet(name) { return /^[A-Za-z_][A-Za-z0-9_.]*$/.test(name) ? name : "'" + name.replace(/'/g, "''") + "'"; }

// ---------------------------------------------------------------- state
function need() { if (!HOME) die("SHEET_HOME is not set. Use the per-session wrapper printed by 'session start' (it sets SHEET_HOME)."); mkdirSync(HOME, { recursive: true }); }
const statePath = () => join(HOME, "state.json");
function loadState() { return existsSync(statePath()) ? JSON.parse(readFileSync(statePath(), "utf8")) : {}; }
function saveState(s) { writeFileSync(statePath(), JSON.stringify(s)); }

function alive(pid) { try { process.kill(pid, 0); return true; } catch { return false; } }

async function post(port, command) {
  const res = await fetch("http://127.0.0.1:" + port + "/", { method: "POST", body: JSON.stringify(command), headers: { "content-type": "application/json" } });
  return await res.json();
}

async function ensureDaemon() {
  const state = loadState();
  if (state.daemon && alive(state.daemon.pid)) {
    try { await fetch("http://127.0.0.1:" + state.daemon.port + "/", { method: "GET" }); return state.daemon; } catch {}
  }
  const dir = join(HOME, "engine");
  mkdirSync(dir, { recursive: true });
  const engine = join(KIT, "engine");
  for (const f of ["sheets.mjs", "engine.wasm"]) copyFileSync(join(engine, f), join(dir, f));
  copyFileSync(join(HERE, "caller.mjs"), join(dir, "caller.mjs"));
  const wr = JSON.parse(readFileSync(join(engine, "wrangler.json"), "utf8"));
  writeFileSync(join(dir, "host.json"), JSON.stringify(HOST));
  const mods = (names) => names.map((n) => "(name = \"" + n + "\", " + (n.endsWith(".wasm") ? "wasm" : "esModule") + " = embed \"" + n + "\")").join(", ");
  const config = "using W = import \"/workerd/workerd.capnp\";\nconst config :W.Config = (\n  sockets = [(name = \"http\", address = \"127.0.0.1:0\", http = (), service = \"caller\")],\n  services = [\n    (name = \"state\", disk = (writable = true)),\n    (name = \"sheets\", worker = (\n      compatibilityDate = \"" + wr.compatibility_date + "\",\n      modules = [" + mods(["sheets.mjs", "engine.wasm"]) + "],\n      bindings = [(name = \"WORKBOOKS\", durableObjectNamespace = \"WorkbookObject\"), (name = \"HOST\", text = embed \"host.json\")],\n      durableObjectNamespaces = [(className = \"WorkbookObject\", uniqueKey = \"bench-sheets\", enableSql = true)],\n      durableObjectStorage = (localDisk = \"state\"))),\n    (name = \"caller\", worker = (\n      compatibilityDate = \"" + wr.compatibility_date + "\",\n      modules = [(name = \"caller.mjs\", esModule = embed \"caller.mjs\")],\n      bindings = [(name = \"SHEETS\", service = (name = \"sheets\", entrypoint = \"Sheets\"))]))\n  ]\n);\n";
  writeFileSync(join(dir, "config.capnp"), config);
  mkdirSync(join(HOME, "state"), { recursive: true });
  const log = openSync(join(HOME, "workerd.log"), "a");
  const workerd = process.env.SHEET_WORKERD || join(KIT, "bin", "workerd");
  const child = spawn(workerd, ["serve", "config.capnp", "-d", "state=" + join(HOME, "state"), "--control-fd", "3"], { cwd: dir, detached: true, stdio: ["ignore", log, log, "pipe"] });
  const port = await new Promise((res, rej) => {
    let buf = "";
    const timer = setTimeout(() => rej(new Error("workerd did not start; see " + join(HOME, "workerd.log"))), 60000);
    child.on("exit", () => rej(new Error("workerd exited; see " + join(HOME, "workerd.log"))));
    child.stdio[3].on("data", (d) => { buf += d; const nl = buf.indexOf("\n"); if (nl >= 0) { clearTimeout(timer); res(JSON.parse(buf.slice(0, nl)).port); } });
  });
  child.unref(); child.stdio[3].destroy(); closeSync(log);
  const fresh = loadState();
  fresh.daemon = { pid: child.pid, port };
  saveState(fresh);
  return fresh.daemon;
}

function ctx(state) {
  return { version: 1, issuedAt: Date.now(), organization: "org_bench", canvas: "cv_bench", workbook: state.workbook,
    actor: { kind: "agent", id: "agent_bench", label: "Agent" }, role: "editor" };
}

const logCall = (rec) => { try { appendFileSync(join(HOME, "calls.jsonl"), JSON.stringify(rec) + "\n"); } catch {} };

async function rpc(method, input, { allowFail = false, bytesIn = 0 } = {}) {
  const daemon = await ensureDaemon();
  const state = loadState();
  if (!state.workbook && method !== "open" && method !== "create") die("no workbook loaded: run 'sheet import FILE.xlsx' first");
  const t0 = Date.now();
  const reply = await post(daemon.port, { method, args: [ctx(state), input] });
  const ms = Date.now() - t0;
  if (reply.settled !== "resolved") { logCall({ ts: t0, method, ms, ok: false, error: "rejected" }); die("engine error: " + reply.error); }
  const o = reply.outcome;
  logCall({ ts: t0, method, ms, ok: o.ok, engineMs: reply.ms, code: o.ok ? undefined : o.code });
  if (!o.ok && !allowFail) die(o.code + ": " + o.message + (o.details ? " " + JSON.stringify(o.details) : ""));
  return o;
}

let sheetNames = null;
async function names() {
  if (!sheetNames) { const o = await rpc("inspect", {}); sheetNames = new Map(o.value.sheets.map(([id, n]) => [id, n])); }
  return sheetNames;
}
async function addr(sheetId, row, col) { const m = await names(); return quoteSheet(m.get(sheetId) ?? "sheet" + sheetId) + "!" + colName(col) + row; }

// ---------------------------------------------------------------- commands
const argv = process.argv.slice(2);
const flag = (name) => { const i = argv.indexOf(name); if (i >= 0) { argv.splice(i, 1); return true; } return false; };
const option = (name) => { const i = argv.indexOf(name); if (i >= 0) { const v = argv[i + 1]; argv.splice(i, 2); return v; } return undefined; };
const asJson = flag("--json");
const cmd = argv.shift();
const show = (o) => out(JSON.stringify(o.value, null, asJson ? 0 : 2));

async function main() {
  if (!cmd || cmd === "help" || cmd === "--help" || cmd === "-h") { process.stdout.write(HELP); return; }
  need();
  const state0 = loadState();
  const nextKey = () => { const s = loadState(); s.key = (s.key ?? 0) + 1; saveState(s); return s.key; };
  switch (cmd) {
    case "import": {
      const file = argv.shift(); if (!file) die("usage: sheet import FILE.xlsx");
      const bytes = readFileSync(file);
      const format = /\.csv$/i.test(file) ? "csv" : "xlsx";
      const id = "wb_" + randomBytes(16).toString("hex");
      const daemon = await ensureDaemon();
      const st = loadState(); st.workbook = id; saveState(st);
      sheetNames = null;
      const t0 = Date.now();
      const o = await rpc("open", { format, bytes: { $bytes: bytes.toString("base64") } }, { allowFail: true });
      if (!o.ok) { const s = loadState(); delete s.workbook; saveState(s); die(o.code + ": " + o.message + (o.details ? " " + JSON.stringify(o.details) : "")); }
      const st2 = await rpc("stats", {}, { allowFail: true });
      out("loaded " + basename(file) + " in " + (Date.now() - t0) + " ms; tx " + o.value.tx + (st2.ok ? "; " + st2.value.cells + " cells, " + st2.value.formulaCells + " formula cells, " + st2.value.sheets + " tabs" : ""));
      return;
    }
    case "info": {
      const o = await rpc("inspect", {}); const s = await rpc("stats", {});
      if (asJson) { out(JSON.stringify({ inspect: o.value, stats: s.value })); return; }
      out("tx " + o.value.tx + "; " + s.value.cells + " cells, " + s.value.formulaCells + " formula cells");
      out("tabs: " + o.value.sheets.map(([id, n]) => n + " (id " + id + ")").join(", "));
      out("names: " + (o.value.names.length ? o.value.names.map((n) => n.name + " = " + n.definition).join("; ") : "(none)"));
      return;
    }
    case "describe": {
      const budget = Number(argv.shift() ?? option("--budget") ?? 4000);
      const o = await rpc("describe", { budget }, { allowFail: true });
      if (!o.ok) {
        if (o.code === "BudgetUnverified") die("the catalogue needs up to " + o.details.upperBoundBytes + " bytes, more than the budget " + budget + ". Retry: sheet describe " + o.details.upperBoundBytes);
        die(o.code + ": " + o.message);
      }
      out(JSON.stringify(o.value));
      return;
    }
    case "read": {
      const ref = argv.shift(); if (!ref) die("usage: sheet read REF [--formulas] [--display] [--json]");
      const formulas = flag("--formulas"), display = flag("--display");
      const input = { ref }; if (formulas) input.formulas = true; if (display) input.display = true;
      const lim = option("--limit"); if (lim) input.limit = Number(lim);
      const at = option("--at"); if (at !== undefined) input.at = String(at);
      const o = await rpc("read", input);
      const v = o.value;
      if (asJson) { out(JSON.stringify(v)); return; }
      const res = await rpc("resolve", { ref });
      const r = res.value;
      out(r.canonical + "  (tx " + v.tx + (input.at !== undefined ? "; values as they were after tx " + input.at : "") + ")");
      const header = ["", ...Array.from({ length: v.cols }, (_, j) => colName(r.left + j))];
      const rows = [header.join("\t")];
      for (let i = 0; i < v.rows; i++) {
        const cells = [];
        for (let j = 0; j < v.cols; j++) {
          let t = display && v.display ? v.display[i][j] : cellText(v.values[i][j]);
          const f = formulas && v.formulas ? v.formulas[i][j] : null;
          if (f) t += "\t[" + (f.startsWith("=") ? f : "=" + f) + "]";
          cells.push(t);
        }
        rows.push([String(r.top + i), ...cells].join("\t"));
      }
      out(rows.join("\n"));
      return;
    }
    case "apply": {
      const file = option("--file");
      const diffN = Number(option("--diff") ?? 25);
      let edits;
      if (file) edits = JSON.parse(readFileSync(file, "utf8"));
      else {
        edits = argv.map((a) => { const i = a.indexOf("="); if (i < 1) die("edit must look like REF=INPUT, got: " + a); return { ref: a.slice(0, i), input: a.slice(i + 1) }; });
      }
      if (!edits.length) die("no edits given");
      const o = await rpc("apply", { requestId: nextKey(), edits, diffLimit: Math.max(0, diffN) });
      sheetNames = null;
      if (asJson) { out(JSON.stringify(o.value)); return; }
      const v = o.value;
      out("applied " + edits.length + " edit(s) as tx " + v.tx + "; " + v.counts.inputs + " input cell(s) set, " + v.counts.recomputed + " dependent cell(s) recomputed");
      if (v.diff) {
        const line = async (c) => (await addr(c.sheet_id, c.row, c.col)) + ": " + cellText(c.before) + " -> " + cellText(c.after);
        for (const c of v.diff.changed_inputs.slice(0, diffN)) out("  set " + await line(c));
        const rec = v.diff.recomputed_dependents;
        for (const c of rec.slice(0, diffN)) out("  " + await line(c));
        if (v.counts.recomputed > rec.length || v.truncated) out("  ... " + (v.counts.recomputed - rec.length) + " more recomputed cells not listed (use --diff N, or 'sheet read' what you need)");
      }
      return;
    }
    case "trace": {
      const max = Number(option("--max") ?? 120);
      const all = flag("--all");
      const ref = argv.shift(); if (!ref) die("usage: sheet trace REF [--max N | --all]");
      const o = await rpc("traceCell", { ref });
      if (asJson) { out(JSON.stringify(o.value)); return; }
      const nodes = o.value.proof.nodes;
      const key = (c) => c.join(",");
      const byCell = new Map(nodes.map((n) => [key(n.cell), n]));
      const order = []; const seen = new Set();
      const queue = [key(o.value.proof.target)];
      while (queue.length) {
        const k = queue.shift();
        if (seen.has(k) || !byCell.has(k)) continue;
        seen.add(k); order.push(byCell.get(k));
        for (const r of byCell.get(k).reads) if (Array.isArray(r)) queue.push(key(r));
      }
      for (const n of nodes) if (!seen.has(key(n.cell))) order.push(n);
      const shown = all ? order : order.slice(0, max);
      out("trace of " + ref + ": " + nodes.length + " cell(s) in the dependency tree, nearest first (cell = value  [formula]  <- reads)" + (shown.length < order.length ? "; showing " + shown.length + ", use --max N or --all for more, or trace an intermediate cell" : ""));
      for (const n of shown) {
        const [sid, row, col] = n.cell;
        const reads = await Promise.all(n.reads.map(async (r) => Array.isArray(r) && r.length >= 3 ? addr(r[0], r[1], r[2]) : JSON.stringify(r)));
        out((await addr(sid, row, col)) + " = " + cellText(n.value) + (n.formula ? "  [" + (n.formula.startsWith("=") ? n.formula : "=" + n.formula) + "]" : "") + (reads.length ? "  <- " + (reads.length > 12 ? reads.slice(0, 12).join(" ") + " ... (" + reads.length + " reads)" : reads.join(" ")) : ""));
      }
      return;
    }
    case "changes": {
      const inputsOnly = flag("--inputs"), uncapped = flag("--all");
      const tx = argv.shift(); if (!tx) die("usage: sheet changes TX [--inputs] [--all]");
      const o = await rpc("changesSince", { tx: String(tx) });
      if (asJson) { out(JSON.stringify(o.value)); return; }
      out("now at tx " + o.value.tx + "; " + o.value.changes.length + " transaction(s) since tx " + tx);
      for (const c of o.value.changes) {
        const cells = c.cells === null ? null : inputsOnly ? c.cells.filter((x) => !x.formula) : c.cells;
        out("tx " + c.tx + (cells === null ? " (too many cells to list)" : ": " + cells.length + (inputsOnly ? " typed-in" : "") + " cell(s)") + (c.truncated ? " [truncated]" : ""));
        const cap = uncapped ? Infinity : 40;
        for (const s of (cells ?? []).slice(0, cap)) out("  " + (await addr(s.sheet_id, s.row, s.col)) + " = " + cellText(s.value) + (s.formula ? "  [" + (s.formula.startsWith("=") ? s.formula : "=" + s.formula) + "]" : ""));
        if ((cells ?? []).length > cap) out("  ... " + (cells.length - cap) + " more (use --all, or --json)");
      }
      return;
    }
    case "last-edited": {
      const since = option("--since");
      const ref = argv.shift(); if (!ref) die("usage: sheet last-edited REF [--since TX]");
      const o = await rpc("lastEdited", { ref });
      if (asJson || since === undefined) { out(JSON.stringify(o.value)); return; }
      const res = await rpc("resolve", { ref });
      const r = res.value;
      const nm = await names();
      const sheet = quoteSheet(nm.get(r.sheet_id));
      const hits = [];
      o.value.cells.forEach((row, i) => row.forEach((p, j) => { if (p && BigInt(p.tx) > BigInt(since)) hits.push(sheet + "!" + colName(r.left + j) + (r.top + i) + ": tx " + p.tx); }));
      out(hits.length + " cell(s) set after tx " + since + " in " + r.canonical);
      for (const h of hits) out(h);
      return;
    }
    case "verify": { const o = await rpc("verifyIntegrity", {}); out(JSON.stringify(o.value)); return; }
    case "revert": {
      const tx = argv.shift(); if (!tx) die("usage: sheet revert TX");
      const o = await rpc("revertTo", { requestId: nextKey(), tx: String(tx) });
      sheetNames = null; out("reverted to the state at tx " + tx + " as new tx " + o.value.tx); return;
    }
    case "import-csv": {
      const file = argv.shift(), ref = argv.shift(); if (!file || !ref) die("usage: sheet import-csv FILE.csv REF");
      const t0 = Date.now();
      const o = await rpc("importCsv", { requestId: nextKey(), ref, bytes: { $bytes: readFileSync(file).toString("base64") } });
      sheetNames = null;
      out("imported " + basename(file) + " at " + ref + " in " + (Date.now() - t0) + " ms as tx " + o.value.tx + "; " + JSON.stringify(o.value.counts));
      return;
    }
    case "export": {
      const at = option("--at");
      const file = argv.shift(); if (!file) die("usage: sheet export OUT.xlsx [--at TX]");
      const o = await rpc("export", at !== undefined ? { at: String(at) } : {});
      mkdirSync(dirname(resolve(file)), { recursive: true });
      writeFileSync(file, Buffer.from(o.value.bytes.$bytes, "base64"));
      out("exported tx " + o.value.tx + " to " + file); return;
    }
    case "raw": {
      const method = argv.shift(); const input = JSON.parse(argv.shift() ?? "{}");
      const o = await rpc(method, input, { allowFail: true });
      out(JSON.stringify(o)); return;
    }
    case "stop": {
      const s = loadState();
      if (s.daemon && alive(s.daemon.pid)) { process.kill(s.daemon.pid, "SIGTERM"); out("stopped"); } else out("not running");
      return;
    }
    default: die("unknown command '" + cmd + "'. Run 'sheet help'.");
  }
}
main().catch((e) => die(String(e?.message ?? e)));
