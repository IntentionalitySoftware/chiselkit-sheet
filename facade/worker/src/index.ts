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
// transaction, seq == tx_id, the load first. With audit in HOST, the private
// state_commitment row holds the M4 full-state SHA-256 after load, update and
// restore. A new object with an existing journal replays it with the recorded
// clocks and seeds; HOST inputs apply only to new transactions.
//
// No engine value is ever a JavaScript number. HOST is the raw host.json text
// (a `text` binding), parsed by Rust; a `json` binding would already have
// rounded a u64 seed above 2^53, so it is refused. Seeds, clocks and tx ids
// live only inside the Rust-encoded RowDelta TEXT of each journal row, which
// JavaScript stores and reads back without parsing; seq is only the row's
// ordinal.

import { DurableObject } from "cloudflare:workers";
import wasmModule from "./facade.wasm";
import { Facade, initSync } from "../build/pkg/engine_facade_wasm.js";

interface Env {
  FACADE: DurableObjectNamespace;
  BUNDLE: string;
  /** The raw text of host.json. */
  HOST?: unknown;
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

/** HOST's raw text for Rust to parse; anything but a `text` binding fails closed. */
function hostText(host: unknown): string | undefined {
  if (host === undefined || typeof host === "string") return host;
  throw JSON.stringify({
    code: "InvalidHost",
    message: "HOST must be a text binding holding host.json: a json binding rounds u64 seeds above 2^53",
  });
}

function entropy(): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(8));
}

function httpError(status: number, message: string): Response {
  const body = JSON.stringify({ jsonrpc: "2.0", id: null, error: { code: -32000, message } });
  return new Response(body, { status, headers: { "content-type": "application/json" } });
}

/**
 * The body bytes, at most MAX_MESSAGE + 1 of them. The rest of a longer body
 * is read and discarded, so the client is never cut off mid-send and always
 * receives the "Request too large" answer.
 */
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
  }

  private open(): Facade {
    if (this.facade) return this.facade;
    ensureWasm();
    const rows = this.sql.exec<{ seq: number; delta: string }>("SELECT seq, delta FROM journal ORDER BY seq").toArray();
    rows.forEach((row, i) => {
      if (row.seq !== i + 1) throw new Error("journal sequence is not contiguous from 1");
    });
    const host = hostText(this.env.HOST);
    let facade: Facade;
    if (rows.length === 0) {
      facade = new Facade(this.env.BUNDLE, host, Date.now(), entropy());
    } else {
      facade = Facade.restore(this.env.BUNDLE, "[" + rows.map((row) => row.delta).join(",") + "]", host);
    }
    this.persisted = rows.length;
    this.commit(facade, true);
    this.facade = facade;
    return facade;
  }

  /** Appends the new journal rows and the commitment in one SQLite transaction. */
  private commit(facade: Facade, always: boolean) {
    const fresh = facade.journalSince(this.persisted);
    if (fresh.length === 0 && !always) return;
    const digest = facade.stateDigest();
    this.ctx.storage.transactionSync(() => {
      fresh.forEach((delta, i) => this.sql.exec("INSERT INTO journal(seq, delta) VALUES (?, ?)", this.persisted + i + 1, delta));
      if (digest !== "") {
        this.sql.exec("CREATE TABLE IF NOT EXISTS state_commitment(digest TEXT NOT NULL)");
        this.sql.exec("DELETE FROM state_commitment");
        this.sql.exec("INSERT INTO state_commitment(digest) VALUES (?)", digest);
      }
    });
    this.persisted += fresh.length;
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
    let facade: Facade;
    try {
      facade = this.open();
    } catch (error) {
      // A typed refusal (bad host configuration, or a load the engine
      // rejects): the same JSON the CLI ends stderr with, and no journal row.
      if (typeof error === "string") return new Response(error, { status: 500, headers: { "content-type": "application/json" } });
      throw error;
    }
    const reply = facade.call(message, Date.now(), entropy());
    try {
      this.commit(facade, false);
    } catch (error) {
      this.facade = undefined;
      throw error;
    }
    if (reply === "") return new Response(null, { status: 202 });
    return new Response(reply, { status: 200, headers: { "content-type": "application/json" } });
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
