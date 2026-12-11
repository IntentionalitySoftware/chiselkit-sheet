// The hosted M6 runtime: a Worker that routes POST /mcp/<workbook-id> to one
// SQLite Durable Object per workbook. Each object runs the generated facade
// (Rust, compiled to WASM) behind a stateless Streamable HTTP MCP server.
// The MCP surface is the generated tools/list and tools/call only; every
// other path is 404, every other method 405, every other RPC method -32601.
//
// Storage: journal(seq, delta) holds one M2 RowDelta per committed
// transaction, seq == tx_id, the load first. With HOST.audit, the private
// state_commitment row holds the M4 full-state SHA-256 after load, update and
// restore. A new object with an existing journal replays it with the recorded
// clocks and seeds; HOST inputs apply only to new transactions.

import { DurableObject } from "cloudflare:workers";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { WebStandardStreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/webStandardStreamableHttp.js";
import {
  CallToolRequestSchema,
  ErrorCode,
  ListToolsRequestSchema,
  McpError,
  type CallToolResult,
  type Tool,
} from "@modelcontextprotocol/sdk/types.js";
import wasmModule from "./facade.wasm";
import { Facade, initSync } from "../build/pkg/engine_facade_wasm.js";

interface HostInputs {
  clock_ms: number;
  seed: number;
}

interface HostConfig {
  load?: HostInputs;
  edit?: HostInputs;
  audit?: boolean;
}

interface Env {
  FACADE: DurableObjectNamespace;
  BUNDLE: string;
  HOST?: HostConfig;
}

const ROUTE = /^\/mcp\/([A-Za-z0-9._~-]{1,128})$/;
const MAX_BODY = 1 << 20;

let wasmReady = false;
function ensureWasm() {
  if (!wasmReady) {
    initSync({ module: wasmModule });
    wasmReady = true;
  }
}

function inputs(configured: HostInputs | undefined): { clock: number; seed: bigint } {
  if (configured) return { clock: configured.clock_ms, seed: BigInt(configured.seed) };
  const words = crypto.getRandomValues(new Uint32Array(2));
  return { clock: Date.now(), seed: (BigInt(words[0] & 0x7fffffff) << 32n) | BigInt(words[1]) };
}

export class FacadeObject extends DurableObject<Env> {
  private facade?: Facade;
  private tools: Tool[] = [];
  private persisted = 0;
  private readonly sql: SqlStorage;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
    if (env.HOST?.audit) this.sql.exec("CREATE TABLE IF NOT EXISTS state_commitment(digest TEXT NOT NULL)");
  }

  private open(): Facade {
    if (this.facade) return this.facade;
    ensureWasm();
    const rows = this.sql.exec<{ seq: number; delta: string }>("SELECT seq, delta FROM journal ORDER BY seq").toArray();
    rows.forEach((row, i) => {
      if (row.seq !== i + 1) throw new Error("journal sequence is not contiguous from 1");
    });
    let facade: Facade;
    if (rows.length === 0) {
      const load = inputs(this.env.HOST?.load);
      facade = new Facade(this.env.BUNDLE, load.clock, load.seed);
    } else {
      facade = Facade.restore(this.env.BUNDLE, "[" + rows.map((row) => row.delta).join(",") + "]");
    }
    this.persisted = rows.length;
    this.tools = JSON.parse(facade.tools()) as Tool[];
    this.commit(facade, true);
    this.facade = facade;
    return facade;
  }

  /** Appends the new journal rows and the commitment in one SQLite transaction. */
  private commit(facade: Facade, always: boolean) {
    const fresh = facade.journalSince(this.persisted);
    if (fresh.length === 0 && !always) return;
    this.ctx.storage.transactionSync(() => {
      fresh.forEach((delta, i) => this.sql.exec("INSERT INTO journal(seq, delta) VALUES (?, ?)", this.persisted + i + 1, delta));
      if (this.env.HOST?.audit) {
        this.sql.exec("DELETE FROM state_commitment");
        this.sql.exec("INSERT INTO state_commitment(digest) VALUES (?)", facade.stateDigest());
      }
    });
    this.persisted += fresh.length;
  }

  private call(name: string, args: unknown): CallToolResult {
    const facade = this.open();
    const edit = inputs(this.env.HOST?.edit);
    const reply = JSON.parse(facade.call(name, JSON.stringify(args ?? {}), edit.clock, edit.seed));
    if (reply.unknownTool === true) throw new McpError(ErrorCode.InvalidParams, "Unknown tool: " + name);
    try {
      this.commit(facade, false);
    } catch (error) {
      this.facade = undefined;
      throw error;
    }
    return reply as CallToolResult;
  }

  async fetch(request: Request): Promise<Response> {
    this.open();
    const server = new Server(
      { name: "chiselkit-facade", version: "0.1.0" },
      { capabilities: { tools: { listChanged: false } } },
    );
    server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: this.tools }));
    server.setRequestHandler(CallToolRequestSchema, async (req) => this.call(req.params.name, req.params.arguments));
    const transport = new WebStandardStreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
    await server.connect(transport);
    return transport.handleRequest(request);
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const match = ROUTE.exec(new URL(request.url).pathname);
    if (!match) return new Response("not found", { status: 404 });
    if (request.method !== "POST") return new Response("method not allowed", { status: 405, headers: { allow: "POST" } });
    const length = Number(request.headers.get("content-length") ?? "0");
    if (length > MAX_BODY) return new Response("payload too large", { status: 413 });
    return env.FACADE.get(env.FACADE.idFromName(match[1])).fetch(request);
  },
};
