// The hosted M6 runtime: a Worker that routes POST /mcp/<workbook-id> to one
// SQLite Durable Object per workbook. Each object runs the generated facade
// (Rust, compiled to WASM) behind MCP Streamable HTTP (stateless, JSON
// responses).
//
// This file only frames HTTP. The raw body bytes of each message go to the
// WASM endpoint unparsed, and its response text comes back unchanged: the
// same Rust routing policy and rmcp model types the stdio CLI uses decode
// every client value and encode every result, so both hosts answer every
// message with the same bytes. JavaScript never parses or re-serializes a
// JSON-RPC message, so it cannot drop a sign, round a number or rewrite a
// string.
//
// Storage: journal(seq, delta) holds one M2 RowDelta per committed
// transaction, seq == tx_id, the load first. With HOST.audit, the private
// state_commitment row holds the M4 full-state SHA-256 after load, update and
// restore. A new object with an existing journal replays it with the recorded
// clocks and seeds; HOST inputs apply only to new transactions.

import { DurableObject } from "cloudflare:workers";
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
  m7_trace?: boolean;
}

type Receipt = { rid: number; result: string };

interface Env {
  FACADE: DurableObjectNamespace;
  BUNDLE: string;
  HOST?: HostConfig;
}

const ROUTE = /^\/mcp\/([A-Za-z0-9._~-]{1,128})$/;
const PROTOCOL = "2025-06-18";
/** engine_facade_mcp::MAX_MESSAGE: one more byte is enough for WASM to refuse the message. */
const MAX_MESSAGE = 1 << 20;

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

function httpError(status: number, message: string): Response {
  const body = JSON.stringify({ jsonrpc: "2.0", id: null, error: { code: -32000, message } });
  return new Response(body, { status, headers: { "content-type": "application/json" } });
}

/** The body bytes, at most MAX_MESSAGE + 1 of them. */
async function body(request: Request): Promise<Uint8Array> {
  const out = new Uint8Array(MAX_MESSAGE + 1);
  let size = 0;
  if (request.body) {
    const reader = request.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const take = Math.min(value.length, out.length - size);
      out.set(value.subarray(0, take), size);
      size += take;
      if (size === out.length) {
        await reader.cancel();
        break;
      }
    }
  }
  return out.subarray(0, size);
}

export class FacadeObject extends DurableObject<Env> {
  private facade?: Facade;
  private persisted = 0;
  private readonly sql: SqlStorage;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS receipts(request_id INTEGER PRIMARY KEY, tx INTEGER NOT NULL UNIQUE REFERENCES journal(seq), result TEXT NOT NULL)");
    if (env.HOST?.audit) this.sql.exec("CREATE TABLE IF NOT EXISTS state_commitment(digest TEXT NOT NULL)");
  }

  private trace(action: string, rid: number, tx: number) {
    if (this.env.HOST?.m7_trace) console.log("M7 " + JSON.stringify({ action, state: { rid, tx } }));
  }

  private async open(): Promise<Facade> {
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
      this.trace("LoadApply", 0, 1);
    } else {
      facade = Facade.restore(this.env.BUNDLE, "[" + rows.map((row) => row.delta).join(",") + "]");
    }
    this.persisted = rows.length;
    try {
      await this.commit(facade, true);
    } catch (error) {
      facade.free();
      throw error;
    }
    this.trace(rows.length ? "Restart" : "LoadAppend", 0, this.persisted);
    this.facade = facade;
    return facade;
  }

  /** Appends the new journal rows and the commitment in one SQLite transaction. */
  private async commit(facade: Facade, always: boolean, key?: number, receipt?: Receipt) {
    const fresh = facade.journalSince(this.persisted);
    const tx = this.persisted + fresh.length;
    if (receipt && fresh.length !== 1) throw new Error("receipt without one new journal row");
    if (fresh.length === 0 && !always) return;
    if (key !== undefined && !receipt) throw new Error("keyed journal row without receipt");
    if (receipt) this.trace("Apply", receipt.rid, tx);
    this.ctx.storage.transactionSync(() => {
      fresh.forEach((delta, i) => this.sql.exec("INSERT INTO journal(seq, delta) VALUES (?, ?)", this.persisted + i + 1, delta));
      if (receipt) this.sql.exec("INSERT INTO receipts(request_id, tx, result) VALUES (?, ?, ?)", receipt.rid, tx, receipt.result);
      if (this.env.HOST?.audit) {
        this.sql.exec("DELETE FROM state_commitment");
        this.sql.exec("INSERT INTO state_commitment(digest) VALUES (?)", facade.stateDigest());
      }
    });
    await this.ctx.storage.sync();
    this.persisted = tx;
    if (receipt) this.trace("JournalAppend", receipt.rid, tx);
  }

  async fetch(request: Request): Promise<Response> {
    const accept = request.headers.get("accept") ?? "";
    if (!accept.includes("application/json") || !accept.includes("text/event-stream")) {
      return httpError(406, "Not Acceptable: Client must accept both application/json and text/event-stream");
    }
    if (!(request.headers.get("content-type") ?? "").includes("application/json")) {
      return httpError(415, "Unsupported Media Type: Content-Type must be application/json");
    }
    const version = request.headers.get("mcp-protocol-version");
    if (version !== null && version !== PROTOCOL) {
      return httpError(400, "Bad Request: Unsupported protocol version " + version);
    }
    const message = await body(request);
    return this.ctx.blockConcurrencyWhile(() => this.serve(message));
  }

  private async serve(message: Uint8Array): Promise<Response> {
    const facade = await this.open();
    let edit: ReturnType<typeof inputs> | undefined;
    const editInputs = () => edit ??= inputs(this.env.HOST?.edit);
    let key: number | undefined;
    let receipt: Receipt | undefined;
    let ack: { rid: number; tx: number } | undefined;
    let reply: string;
    try {
      reply = facade.call(message, {
        get clock() { return editInputs().clock; },
        get seed() { return editInputs().seed; },
        lookup: (rid: number) => {
          key = rid;
          const [row] = this.sql.exec<{ tx: number; result: string }>(
            "SELECT tx, result FROM receipts WHERE request_id = ?", rid,
          ).toArray();
          if (row) {
            this.trace("Reuse", rid, row.tx);
            ack = { rid, tx: row.tx };
          }
          return row?.result;
        },
        applied: (rid: number, result: string) => { receipt = { rid, result }; },
      });
      await this.commit(facade, false, key, receipt);
    } catch (error) {
      this.facade = undefined;
      facade.free();
      throw error;
    }
    if (reply === "") return new Response(null, { status: 202 });
    const response = new Response(reply, { status: 200, headers: { "content-type": "application/json" } });
    if (receipt) this.trace("Ack", receipt.rid, this.persisted);
    else if (ack) this.trace("Ack", ack.rid, ack.tx);
    return response;
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const match = ROUTE.exec(new URL(request.url).pathname);
    if (!match) return new Response("not found", { status: 404 });
    if (request.method !== "POST") return new Response("method not allowed", { status: 405, headers: { allow: "POST" } });
    return env.FACADE.get(env.FACADE.idFromName(match[1])).fetch(request);
  },
};
