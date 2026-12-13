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
// M9 durability: identity(engine, bundle, tx, value_digest) is rewritten with
// every commit; an open whose replayed head does not reproduce the recorded
// digest (or an M6/M7 state_commitment) answers 409 EngineMismatch, and a
// journal whose load is not this bundle's answers 409 BundleMismatch, until
// HOST lists the kind in "migrate" (then one migrations row records it, and
// the journal and receipts are kept). Every SNAPSHOT_EVERY rows a checkpoint
// of the head goes to snapshots/snapshot_parts in the commit's transaction;
// cold open resumes from the newest one of this engine that reproduces its
// digest and replays only the rows after it, else replays the whole journal.
//
// No engine value is ever a JavaScript number. HOST is the raw host.json text
// (a `text` binding), parsed by Rust; a `json` binding would already have
// rounded a u64 seed above 2^53, so it is refused. Seeds, clocks and tx ids
// live only inside the Rust-encoded RowDelta TEXT of each journal row, which
// JavaScript stores and reads back without parsing; seq is only the row's
// ordinal.
//
// Instances: every object in the isolate shares one WebAssembly instance. An
// exception out of any call into it (a trap, or a stack overflow) leaves the
// Rust state undefined, so the instance is lost: no later call reaches it, a
// freed handle of it is just dropped, and the next object to open makes one
// new instance. Every object holding a handle of the lost instance replays its
// own journal on its next request; the failed request commits nothing.

import { DurableObject } from "cloudflare:workers";
import wasmModule from "./facade.wasm";
import { bindings } from "../build/pkg/bindings.js";
import type { Facade, InitOutput } from "../build/pkg/engine_facade_wasm.js";

type Receipt = { rid: number; result: string };

interface Env {
  FACADE?: DurableObjectNamespace;
  BUNDLE?: string;
  /** The raw text of host.json. */
  HOST?: unknown;
}

const ROUTE = /^\/mcp\/([A-Za-z0-9._~-]{1,128})$/;
const PROTOCOL = "2025-06-18";
/** engine_facade_mcp::MAX_MESSAGE: one more byte is enough for WASM to refuse the message. */
const MAX_MESSAGE = 1 << 20;

/** One WebAssembly instance with its own wasm-bindgen glue. */
class Engine {
  /** What was thrown out of the instance, once it is lost. */
  private cause?: { error: unknown };
  readonly Facade: typeof Facade;

  constructor() {
    const glue = bindings((exports) => this.guard(exports));
    glue.initSync({ module: wasmModule });
    this.Facade = glue.Facade;
  }

  /** The exports, cut off from the instance once any call has thrown out of it. */
  private guard(exports: InitOutput): InitOutput {
    const guarded: Record<string, unknown> = {};
    for (const [name, value] of Object.entries(exports)) {
      if (typeof value !== "function") {
        guarded[name] = value;
        continue;
      }
      guarded[name] = (...args: unknown[]) => {
        if (this.cause) {
          // A handle of a lost instance (an explicit free or its finalizer) has nothing left to free.
          if (name === "__wbg_facade_free") return;
          throw this.cause.error;
        }
        try {
          return value(...args);
        } catch (error) {
          this.cause = { error };
          throw error;
        }
      };
    }
    return guarded as unknown as InitOutput;
  }

  get lost(): boolean {
    return this.cause !== undefined;
  }
}

let engine: Engine | undefined;
function liveEngine(): Engine {
  if (!engine || engine.lost) engine = new Engine();
  return engine;
}

/** The engine release id INFO("release") answers, from engine-core's version (build.mjs). */
declare const RELEASE: string;

/** The SHA-256 of `text`'s UTF-8 bytes, lowercase hex. */
async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Open refusals: every request to such a workbook answers 409 with the code. */
const OPEN_REFUSALS = new Set(["EngineMismatch", "BundleMismatch", "MigrationFailed"]);
/** A snapshot of the committed head at least every this many journal rows. */
const SNAPSHOT_EVERY = 64;
/** Snapshot part size, under Durable Object SQLite's 8 MB value limit. */
const PART_BYTES = 4_000_000;
const SHA256 = /^[0-9a-f]{64}$/;

type Migration = { kind: "engine" | "bundle"; atTx: number; before: string; after: string };

/** The code of a typed refusal (a JSON string thrown by Rust). */
function refusalCode(error: unknown): string | undefined {
  if (typeof error !== "string") return undefined;
  try {
    const code = JSON.parse(error)?.code;
    return typeof code === "string" ? code : undefined;
  } catch {
    return undefined;
  }
}

/**
 * The largest result a write may commit, in UTF-8 bytes of its JSON-RPC
 * response; a larger one is refused with ResultTooLarge (409) before anything
 * commits. Its receipt is stored in parts of at most PART_BYTES. Building a
 * response takes about 6.5 times its size in WASM memory, so 10 MiB keeps a
 * write well within a 128 MB isolate.
 */
const MAX_RESULT = 10 * 1024 * 1024;

/** The UTF-8 length of `text`, without encoding it. */
function utf8Length(text: string): number {
  let bytes = text.length;
  for (let i = 0; i < text.length; i++) {
    const unit = text.charCodeAt(i);
    if (unit >= 0x80) bytes += unit < 0x800 || (unit >= 0xd800 && unit < 0xe000) ? 1 : 2;
  }
  return bytes;
}

/** The text whose UTF-8 bytes `chunks` split into `parts`. */
function joinParts(parts: ArrayBuffer[]): string {
  const decoder = new TextDecoder();
  return parts.map((bytes, i) => decoder.decode(bytes, { stream: i + 1 < parts.length })).join("");
}

/** The UTF-8 bytes of `text` in parts of at most PART_BYTES. */
function chunks(text: string): ArrayBuffer[] {
  const bytes = new TextEncoder().encode(text);
  const parts: ArrayBuffer[] = [];
  for (let start = 0; start < bytes.length || parts.length === 0; start += PART_BYTES) {
    parts.push(bytes.slice(start, start + PART_BYTES).buffer);
  }
  return parts;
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
  private engine?: Engine;
  private persisted = 0;
  /** The head of the newest stored snapshot, 0 if none. */
  private snapshotTx = 0;
  /** The SHA-256 of the bundle text, for the identity row. */
  private bundle?: string;
  private readonly sql: SqlStorage;
  private readonly tracing = { enabled: false };

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS receipts(request_id INTEGER PRIMARY KEY, tx INTEGER NOT NULL UNIQUE REFERENCES journal(seq), result TEXT NOT NULL)");
  }

  /** The bundle this object serves. */
  protected bundleText(): string {
    return this.env.BUNDLE ?? "";
  }

  private trace(action: string, rid: number, tx: number) {
    if (this.tracing.enabled) console.log("M7 " + JSON.stringify({ action, state: { rid, tx } }));
  }

  private hasTable(name: string): boolean {
    return this.sql.exec("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", name).toArray().length > 0;
  }

  /**
   * The value digest the committed head must reproduce: the identity row's,
   * or an M6/M7-era object's state_commitment. An object with neither (or a
   * commitment that is not a SHA-256) is adopted as it replays.
   */
  private recordedDigest(): string | undefined {
    if (this.hasTable("identity")) {
      const [row] = this.sql.exec<{ value_digest: string }>("SELECT value_digest FROM identity").toArray();
      if (row) return row.value_digest;
    }
    if (this.hasTable("state_commitment")) {
      const [row] = this.sql.exec<{ digest: string }>("SELECT digest FROM state_commitment").toArray();
      if (row && SHA256.test(row.digest)) return row.digest;
    }
    return undefined;
  }

  /** The text of a receipt stored in parts. */
  private receiptParts(rid: number): string {
    const parts = this.sql.exec<{ bytes: ArrayBuffer }>(
      "SELECT bytes FROM receipt_parts WHERE request_id = ? ORDER BY part", rid,
    ).toArray();
    if (parts.length === 0) throw new Error("receipt " + rid + " has no parts");
    return joinParts(parts.map((part) => part.bytes));
  }

  /** The bundle digest of the identity row, if there is one. */
  private recordedBundle(): string | undefined {
    if (!this.hasTable("identity")) return undefined;
    const [row] = this.sql.exec<{ bundle: string }>("SELECT bundle FROM identity").toArray();
    return row?.bundle;
  }

  /**
   * Replays the journal (see Facade.restore for `mode` and `recorded`), from
   * this engine's newest snapshot when it reproduces its digest.
   */
  private replay(engine: Engine, rows: { delta: string }[], host: string | undefined, mode: number, recorded?: string): Facade {
    let checkpoint: string | undefined;
    let digest: string | undefined;
    let at = 0;
    if (mode !== 2 && this.hasTable("snapshots")) {
      const [newest] = this.sql.exec<{ tx: number; parts: number; value_digest: string }>(
        "SELECT tx, parts, value_digest FROM snapshots WHERE engine = ? ORDER BY tx DESC LIMIT 1", RELEASE,
      ).toArray();
      if (newest && newest.tx >= 1 && newest.tx <= rows.length) {
        const parts = this.sql.exec<{ bytes: ArrayBuffer }>(
          "SELECT bytes FROM snapshot_parts WHERE tx = ? ORDER BY part", newest.tx,
        ).toArray();
        if (parts.length === newest.parts) {
          checkpoint = joinParts(parts.map((part) => part.bytes));
          digest = newest.value_digest;
          at = newest.tx;
        }
      }
    }
    const facade = engine.Facade.restore(this.bundleText(), "[" + rows.map((row) => row.delta).join(",") + "]",
      host, this.tracing, mode, recorded, checkpoint, digest);
    // A facade resumed from the snapshot holds only the rows after it.
    this.snapshotTx = at > 0 && facade.journalSince(0).length < rows.length ? at : 0;
    return facade;
  }

  private async open(): Promise<Facade> {
    if (this.facade && !this.engine?.lost) return this.facade;
    this.facade = undefined;
    const engine = liveEngine();
    const rows = this.sql.exec<{ seq: number; delta: string }>("SELECT seq, delta FROM journal ORDER BY seq").toArray();
    rows.forEach((row, i) => {
      if (row.seq !== i + 1) throw new Error("journal sequence is not contiguous from 1");
    });
    const host = hostText(this.env.HOST);
    this.bundle ??= await sha256(this.bundleText());
    let facade: Facade;
    let migration: Migration | undefined;
    if (rows.length === 0) {
      facade = new engine.Facade(this.bundleText(), host, Date.now(), entropy(), this.tracing);
      this.trace("LoadApply", 0, 1);
      this.snapshotTx = 0;
    } else {
      const recorded = this.recordedDigest();
      const rebased = this.hasTable("migrations")
        && this.sql.exec("SELECT 1 FROM migrations WHERE kind = 'bundle'").toArray().length > 0
        && this.recordedBundle() === this.bundle;
      try {
        facade = this.replay(engine, rows, host, rebased ? 1 : 0, recorded);
      } catch (error) {
        if (rebased || refusalCode(error) !== "BundleMismatch") throw error;
        facade = this.replay(engine, rows, host, 2);
        migration = { kind: "bundle", atTx: rows.length, before: recorded ?? "", after: facade.stateDigest(true) };
      }
      const value = facade.stateDigest(true);
      if (!migration && recorded !== undefined && value !== recorded) {
        migration = { kind: "engine", atTx: rows.length, before: recorded, after: value };
      }
    }
    this.persisted = rows.length;
    let snapshot: boolean;
    try {
      snapshot = await this.commit(facade, true, undefined, undefined, migration);
    } catch (error) {
      facade.free();
      throw error;
    }
    this.trace(rows.length ? "Restart" : "LoadAppend", 0, this.persisted);
    if (snapshot) this.trace("Snapshot", 0, this.persisted);
    this.engine = engine;
    this.facade = facade;
    return facade;
  }

  /**
   * Appends the new journal rows, the commitment, the identity, a migration
   * and, every SNAPSHOT_EVERY rows, a snapshot in one SQLite transaction.
   */
  private async commit(facade: Facade, always: boolean, key?: number, receipt?: Receipt, migration?: Migration) {
    const fresh = facade.journalSince(this.persisted);
    const tx = this.persisted + fresh.length;
    if (receipt && fresh.length !== 1) throw new Error("receipt without one new journal row");
    if (fresh.length === 0 && !always) return false;
    if (key !== undefined && !receipt) throw new Error("keyed journal row without receipt");
    if (receipt) this.trace("Apply", receipt.rid, tx);
    const digest = facade.stateDigest(false);
    const value = facade.stateDigest(true);
    const release = RELEASE;
    const bundle = this.bundle ?? "";
    const parts = tx - this.snapshotTx >= SNAPSHOT_EVERY ? chunks(facade.journal(true)) : undefined;
    this.ctx.storage.transactionSync(() => {
      fresh.forEach((delta, i) => this.sql.exec("INSERT INTO journal(seq, delta) VALUES (?, ?)", this.persisted + i + 1, delta));
      if (receipt && utf8Length(receipt.result) <= PART_BYTES) {
        this.sql.exec("INSERT INTO receipts(request_id, tx, result) VALUES (?, ?, ?)", receipt.rid, tx, receipt.result);
      } else if (receipt) {
        // A receipt over one part: an empty result, its bytes in receipt_parts.
        this.sql.exec("INSERT INTO receipts(request_id, tx, result) VALUES (?, ?, ?)", receipt.rid, tx, "");
        this.sql.exec("CREATE TABLE IF NOT EXISTS receipt_parts(request_id INTEGER NOT NULL REFERENCES receipts(request_id), part INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY (request_id, part))");
        chunks(receipt.result).forEach((bytes, part) =>
          this.sql.exec("INSERT INTO receipt_parts(request_id, part, bytes) VALUES (?, ?, ?)", receipt!.rid, part, bytes));
      }
      if (migration) {
        this.sql.exec("CREATE TABLE IF NOT EXISTS migrations(seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, at_tx INTEGER NOT NULL, before_digest TEXT NOT NULL, after_digest TEXT NOT NULL, engine TEXT NOT NULL, bundle TEXT NOT NULL)");
        this.sql.exec("INSERT INTO migrations(kind, at_tx, before_digest, after_digest, engine, bundle) VALUES (?, ?, ?, ?, ?, ?)",
          migration.kind, migration.atTx, migration.before, migration.after, release, bundle);
        if (this.hasTable("snapshots")) {
          this.sql.exec("DELETE FROM snapshot_parts");
          this.sql.exec("DELETE FROM snapshots");
        }
      }
      if (digest !== "") {
        this.sql.exec("CREATE TABLE IF NOT EXISTS state_commitment(digest TEXT NOT NULL)");
        this.sql.exec("DELETE FROM state_commitment");
        this.sql.exec("INSERT INTO state_commitment(digest) VALUES (?)", digest);
      }
      this.sql.exec("CREATE TABLE IF NOT EXISTS identity(engine TEXT NOT NULL, bundle TEXT NOT NULL, tx INTEGER NOT NULL, value_digest TEXT NOT NULL)");
      this.sql.exec("DELETE FROM identity");
      this.sql.exec("INSERT INTO identity(engine, bundle, tx, value_digest) VALUES (?, ?, ?, ?)", release, bundle, tx, value);
      if (parts) {
        this.sql.exec("CREATE TABLE IF NOT EXISTS snapshots(tx INTEGER PRIMARY KEY, parts INTEGER NOT NULL, value_digest TEXT NOT NULL, engine TEXT NOT NULL)");
        this.sql.exec("CREATE TABLE IF NOT EXISTS snapshot_parts(tx INTEGER NOT NULL, part INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY (tx, part))");
        this.sql.exec("DELETE FROM snapshot_parts");
        this.sql.exec("DELETE FROM snapshots");
        this.sql.exec("INSERT INTO snapshots(tx, parts, value_digest, engine) VALUES (?, ?, ?, ?)", tx, parts.length, value, release);
        parts.forEach((bytes, part) => this.sql.exec("INSERT INTO snapshot_parts(tx, part, bytes) VALUES (?, ?, ?)", tx, part, bytes));
      }
    });
    await this.ctx.storage.sync();
    this.persisted = tx;
    if (receipt) this.trace("JournalAppend", receipt.rid, tx);
    if (parts) {
      this.snapshotTx = tx;
      if (!always) this.trace("Snapshot", 0, tx);
    }
    return parts !== undefined;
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
    let facade: Facade;
    try {
      facade = await this.open();
    } catch (error) {
      // A typed refusal (bad host configuration, a load the engine rejects,
      // or a workbook this engine or bundle cannot reproduce): the same JSON
      // the CLI ends stderr with, and no journal row.
      if (typeof error === "string") {
        const status = OPEN_REFUSALS.has(refusalCode(error) ?? "") ? 409 : 500;
        return new Response(error, { status, headers: { "content-type": "application/json" } });
      }
      throw error;
    }
    let key: number | undefined;
    let receipt: Receipt | undefined;
    let ack: { rid: number; tx: number } | undefined;
    let reply: string;
    try {
      reply = facade.call(message, {
        get clock() { return Date.now(); },
        get entropy() { return entropy(); },
        lookup: (rid: number) => {
          key = rid;
          const [row] = this.sql.exec<{ tx: number; result: string }>(
            "SELECT tx, result FROM receipts WHERE request_id = ?", rid,
          ).toArray();
          if (!row) return undefined;
          this.trace("Reuse", rid, row.tx);
          ack = { rid, tx: row.tx };
          return row.result === "" ? this.receiptParts(rid) : row.result;
        },
        applied: (rid: number, result: string) => { receipt = { rid, result }; },
      });
      const size = utf8Length(reply);
      if (size > MAX_RESULT && (receipt !== undefined || facade.journalSince(this.persisted).length > 0)) {
        // Nothing of this write is committed: the next request replays the journal.
        this.facade = undefined;
        facade.free();
        return new Response(JSON.stringify({
          code: "ResultTooLarge",
          message: `the write's result is ${size} bytes, over the ${MAX_RESULT}-byte bound; nothing was committed`,
        }), { status: 409, headers: { "content-type": "application/json" } });
      }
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

/**
 * The SQLite Durable Object class serving `bundle`, the text of a bundle
 * shipped as a Text module of the Worker script (never a text binding:
 * Cloudflare refuses bindings over 5.1 kB). One class per bundle.
 */
export function facadeClass(bundle: string): typeof FacadeObject {
  return class extends FacadeObject {
    protected override bundleText(): string {
      return bundle;
    }
  };
}

const ROUTED = /^\/mcp\/([A-Za-z0-9._~-]{1,128})\/([A-Za-z0-9._~-]{1,128})$/;

/**
 * Routes `POST /mcp/<route>/<workbook-id>` to the Durable Object namespace
 * binding `routes[route]`, by `idFromName(<workbook-id>)`; 404 otherwise.
 */
export function router(routes: Record<string, string>): ExportedHandler<Record<string, unknown>> {
  return {
    async fetch(request, env): Promise<Response> {
      const match = ROUTED.exec(new URL(request.url).pathname);
      const binding = match && Object.hasOwn(routes, match[1]) ? env[routes[match[1]]] : undefined;
      if (!match || request.method !== "POST" || !binding) return new Response("not found", { status: 404 });
      const namespace = binding as DurableObjectNamespace;
      return namespace.get(namespace.idFromName(match[2])).fetch(request);
    },
  };
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const match = ROUTE.exec(new URL(request.url).pathname);
    if (!match || !env.FACADE) return new Response("not found", { status: 404 });
    if (request.method !== "POST") return new Response("method not allowed", { status: 405, headers: { allow: "POST" } });
    return env.FACADE.get(env.FACADE.idFromName(match[1])).fetch(request);
  },
};
