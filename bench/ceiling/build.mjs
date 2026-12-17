// Measurement-only build (CHIS-176): the Worker at this commit with its workbook and per-call
// caps raised and two diagnostic RPCs added, for staging measurement of the real walls. Never for
// main or production. It reuses an engine.wasm built from main (no Rust build) and patches a copy of
// sheets/worker/src; sheets/ itself is untouched.
//
//   node bench/ceiling/build.mjs <engine.wasm> <out dir> [cpu_ms]
import { copyFileSync, cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
import { build } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
const [wasm, outArg, cpuMs] = process.argv.slice(2);
const out = resolve(outArg);
rmSync(out, { recursive: true, force: true });
mkdirSync(join(out, "dist"), { recursive: true });
cpSync(join(root, "sheets/worker/src"), join(out, "src"), { recursive: true });
mkdirSync(join(out, "build"), { recursive: true });

function patch(file, from, to) {
  const path = join(out, "src", file);
  const text = readFileSync(path, "utf8");
  if (text.split(from).length !== 2) throw new Error("patch anchor not unique in " + file + ": " + from.slice(0, 60));
  writeFileSync(path, text.replace(from, to));
}

// Raised caps. maxEdits stays 500: the engine (session.rs) enforces it too; importCsv measures large writes.
const RAISED = {
  maxRequestBytes: 33554432, maxReadCells: 2000000, maxResultBytes: 33554432,
  maxChangeCells: 2000000, maxCells: 20000000, maxFormulaCells: 5000000,
  maxImportBytes: 104857600, maxImportExpandedBytes: 1073741824,
  ...(process.env.CEILING_MAX_EDITS ? { maxEdits: Number(process.env.CEILING_MAX_EDITS) } : {}),
};
for (const [key, value] of Object.entries(process.env.CEILING_PROD_CAPS ? {} : RAISED)) {
  const text = readFileSync(join(out, "src/contract.ts"), "utf8");
  const re = new RegExp("(\\n  " + key + ": )[0-9]+,");
  if (!re.test(text)) throw new Error("no limit " + key);
  writeFileSync(join(out, "src/contract.ts"), text.replace(re, "$1" + value + ","));
}

patch("index.ts", "let engine: Engine | undefined;", "let engine: Engine | undefined;\nlet ISOLATE_ID: string | undefined;");
patch("index.ts", "  get lost(): boolean {",
  "  memoryBytes(): number { return this.api ? this.api.memory.buffer.byteLength : -1; }\n  handleCount(): number { return this.handles.size; }\n\n  get lost(): boolean {");
patch("index.ts", "export class Sheets extends WorkerEntrypoint<Env> implements C.SheetsContract {",
  "export class Sheets extends WorkerEntrypoint<Env> implements C.SheetsContract {\n" +
  "  async diag(workbook: string, op: string): Promise<unknown> {\n" +
  "    try { return await (this.env.WORKBOOKS.get(this.env.WORKBOOKS.idFromName(workbook)) as any).diag(op); }\n" +
  "    catch (error) { return { error: String((error as Error)?.message ?? error).slice(0, 300) }; }\n  }");
patch("index.ts", "  async call(method: Method, ctx: Context, input: Input): Promise<Outcome> {",
  "  async diag(op: string): Promise<unknown> {\n" +
  "    return this.ctx.blockConcurrencyWhile(async () => {\n" +
  "      const mem = () => ({ isolate: (ISOLATE_ID ??= crypto.randomUUID().slice(0, 8)), wasmBytes: engine?.memoryBytes() ?? 0, handles: engine?.handleCount() ?? 0, open: this.session !== undefined });\n" +
  "      if (op === \"evict\") { this.drop(); return mem(); }\n" +
  "      if (op === \"digest\" && this.session) { const s = this.session; for (let i = 0; i < 5; i++) s.engine.call({ op: \"digest\", handle: s.handle }); return mem(); }\n" +
  "      if (op === \"evictEngine\") { this.drop(); engine = undefined; return mem(); }\n" +
  "      if (op === \"sql\") {\n" +
  "        const sizes: Record<string, unknown> = { databaseSize: this.ctx.storage.sql.databaseSize };\n" +
  "        for (const [t, col] of [[\"journal\", \"delta\"], [\"base_parts\", \"bytes\"], [\"receipts\", \"result\"], [\"receipt_parts\", \"bytes\"], [\"changes\", \"data\"], [\"snapshot_parts\", \"bytes\"], [\"journal_files\", \"bytes\"], [\"cells\", \"seq\"]]) {\n" +
  "          if (!this.hasTable(t)) continue;\n" +
  "          sizes[t] = this.sql.exec(`SELECT count(*) AS rows, coalesce(sum(length(${col})), 0) AS bytes, coalesce(max(length(${col})), 0) AS maxRow FROM ${t}`).one();\n" +
  "        }\n" +
  "        return { ...mem(), sizes, snapshotTx: this.snapshotTx, head: this.head };\n" +
  "      }\n" +
  "      return mem();\n" +
  "    });\n  }\n\n" +
  "  async call(method: Method, ctx: Context, input: Input): Promise<Outcome> {");

const core = /^version = "([^"]+)"$/m.exec(readFileSync(join(root, "crates/engine-core/Cargo.toml"), "utf8"))[1];
const RELEASE = "chiselkit-sheet-" + core;
const commit = execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim();
copyFileSync(wasm, join(out, "dist/engine.wasm"));
const sha = createHash("sha256").update(readFileSync(wasm)).digest("hex");
// src/index.ts imports ../build/contract for types only; esbuild erases it.
writeFileSync(join(out, "build/contract.ts"), "export {};\n");
await build({
  entryPoints: [join(out, "src", "index.ts")], outfile: join(out, "dist", "sheets.mjs"), bundle: true, format: "esm",
  platform: "browser", conditions: ["workerd", "worker", "browser"], target: "es2022",
  external: ["cloudflare:workers", "./engine.wasm"], define: { RELEASE: JSON.stringify(RELEASE) }, logLevel: "warning",
});
const durableObjects = { bindings: [{ name: "WORKBOOKS", class_name: "WorkbookObject" }] };
writeFileSync(join(out, "dist/wrangler.json"), JSON.stringify({
  name: "chiselkit-staging-ceiling-sheet", main: "sheets.mjs", compatibility_date: "2026-11-01", compatibility_flags: [],
  workers_dev: false, preview_urls: false, no_bundle: true,
  rules: [{ type: "ESModule", globs: ["**/*.mjs"] }, { type: "CompiledWasm", globs: ["**/*.wasm"] }],
  durable_objects: durableObjects, migrations: [{ tag: "v1", new_sqlite_classes: ["WorkbookObject"] }],
  observability: { enabled: false },
  ...(cpuMs ? { limits: { cpu_ms: Number(cpuMs) } } : {}),
}, null, 2) + "\n");
writeFileSync(join(out, "dist/build.json"), JSON.stringify({ commit, engine: RELEASE, engineWasmSha256: sha, raised: process.env.CEILING_PROD_CAPS ? {} : RAISED, cpuMs: cpuMs ?? null }, null, 2) + "\n");
console.log(JSON.stringify({ commit, engine: RELEASE, engineWasmSha256: sha }));
