import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { CallToolRequestSchema, ErrorCode, ListToolsRequestSchema, type CallToolResult, type Tool } from "@modelcontextprotocol/sdk/types.js";
import wasmModule from "./generated/engine_facade_wasm_bg.wasm";
import { Facade, initSync } from "./generated/engine_facade_wasm.js";
import BOOK from "./generated/book.txt";
import FACADE_SPEC from "./generated/app.facade.txt";
import BUILD_INFO from "./generated/build-info.txt";

type Outcome =
  | { ok: true; structured: Record<string, unknown>; text: string }
  | { ok: false; error: { code: string; message: string } };

let wasmReady = false;
function ensureWasm(): number {
  if (wasmReady) return 0;
  const t = performance.now();
  initSync({ module: wasmModule });
  wasmReady = true;
  return performance.now() - t;
}

const hostSeed = () => crypto.getRandomValues(new Uint32Array(1))[0];

export function splitTopLevelArray(json: string): string[] {
  const out: string[] = [];
  let depth = 0, inStr = false, esc = false, start = -1;
  for (let i = 0; i < json.length; i++) {
    const c = json[i];
    if (inStr) {
      if (esc) esc = false;
      else if (c === "\\") esc = true;
      else if (c === '"') inStr = false;
      continue;
    }
    if (c === '"') { inStr = true; if (depth === 1 && start < 0) start = i; continue; }
    if (c === "[" || c === "{") { if (depth === 1 && start < 0) start = i; depth++; continue; }
    if (c === "]" || c === "}") {
      depth--;
      if (depth === 0 && start >= 0) { out.push(json.slice(start, i).trim()); start = -1; }
      continue;
    }
    if (depth === 1) {
      if (c === ",") { if (start >= 0) out.push(json.slice(start, i).trim()); start = -1; }
      else if (start < 0 && !/\s/.test(c)) start = i;
    }
  }
  return out.filter((s) => s.length > 0);
}

/** One workbook: the locked Facade plus its journal persisted append-only in DO SQLite. */
export class FacadeHost {
  readonly tools: Tool[];
  private facade: Facade;
  private readOnly = new Set<string>();
  private persisted: number;
  readonly stats = { wasmInitMs: 0, facadeLoadMs: 0, restored: false, restoredDeltas: 0, calls: 0, startedAt: Date.now(), build: JSON.parse(BUILD_INFO) };

  constructor(private sql: SqlStorage) {
    sql.exec("CREATE TABLE IF NOT EXISTS journal (seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
    const rows = sql.exec<{ delta: string }>("SELECT delta FROM journal ORDER BY seq").toArray();
    this.stats.wasmInitMs = ensureWasm();
    const t = performance.now();
    if (rows.length > 0) {
      this.facade = Facade.restore(BOOK, FACADE_SPEC, "[" + rows.map((r) => r.delta).join(",") + "]");
      this.stats.restored = true;
      this.stats.restoredDeltas = rows.length;
    } else {
      this.facade = new Facade(BOOK, FACADE_SPEC, Date.now(), hostSeed());
    }
    this.stats.facadeLoadMs = performance.now() - t;
    this.persisted = rows.length;
    this.tools = JSON.parse(this.facade.tools()) as Tool[];
    for (const tool of this.tools) if (tool.annotations?.readOnlyHint) this.readOnly.add(tool.name);
  }

  get journalRows() { return this.persisted; }

  private persistJournal() {
    const all = splitTopLevelArray(this.facade.journal());
    for (let i = this.persisted; i < all.length; i++) {
      this.sql.exec("INSERT INTO journal (seq, delta) VALUES (?, ?)", i + 1, all[i]);
    }
    this.persisted = all.length;
  }

  callTool(name: string, args: unknown): CallToolResult {
    this.stats.calls++;
    const out = JSON.parse(this.facade.call(name, JSON.stringify(args ?? {}), Date.now(), hostSeed())) as Outcome;
    if (!out.ok) {
      if (out.error.code === "unknown_tool") throw Object.assign(new Error(`Unknown tool: ${name}`), { code: ErrorCode.InvalidParams });
      return { isError: true, content: [{ type: "text", text: `${out.error.code}: ${out.error.message}` }] };
    }
    if (!this.readOnly.has(name)) this.persistJournal();
    return { isError: false, content: [{ type: "text", text: out.text }], structuredContent: out.structured };
  }

  /** Registers the facade's tools, JSON Schemas passed through unchanged. */
  register(server: Server): Server {
    server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: this.tools }));
    server.setRequestHandler(CallToolRequestSchema, async (req) => this.callTool(req.params.name, req.params.arguments));
    return server;
  }
}

export const newServer = () => new Server({ name: "chiselkit-facade", version: "0.0.1" }, { capabilities: { tools: { listChanged: false } } });
