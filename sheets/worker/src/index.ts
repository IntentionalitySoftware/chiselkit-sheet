// M10 (docs/contracts/m10.md): the M8 session API hosted as a private Worker.
// Callers reach it only through a Service Binding to the `Sheets` entrypoint;
// every workbook is one SQLite Durable Object (`WorkbookObject`), named by
// `ctx.workbook`. `Sheets` validates the context and input shape, refuses a
// viewer's write, and forwards one RPC to the object; every call resolves to
// an Outcome and never rejects.
//
// Storage (per object): meta (tenant pin and load receipt), journal(seq,
// delta, actor, clock_ms) with row 1 the base record and row n+1 the M8 delta
// of tx n, base_parts (the original file), receipts/receipt_parts, cells (the
// newest journal row that wrote each cell), identity, snapshots and
// snapshot_parts, migrations. Tables are created by the first commit, so a
// refused call stores nothing.
//
// Ack ordering: an object serves one call at a time (blockConcurrencyWhile).
// A commit writes its journal row, receipt, provenance, identity and any
// snapshot in one transactionSync, then awaits storage.sync(), and only then
// returns. The output gate holds the RPC reply until the write is durable as
// well, so a reply never outruns its commit; a failure before the sync
// resolves answers EngineUnavailable and a retry under the same key returns
// the receipt if the commit landed.
//
// Destroy: the tombstone is first made durable in a registry object
// ("tombstone:" + workbook, unreachable by callers), then the workbook's own
// storage is erased with deleteAll() and its local tombstone written. Each
// object consults its registry once per wake, so a destroy interrupted after
// the registry write is completed on the next call: no crash leaves an empty
// object that create could make again.
//
// Instances: every object in the isolate shares one WebAssembly instance. An
// exception out of any call into it leaves the Rust state undefined, so the
// instance is lost: no later call reaches it, and every object holding a
// handle of it replays its journal on its next call. Each handle is owned by
// a weak reference to its object, and the handles of evicted objects are
// closed the next time any object opens a session.

import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";
import wasmModule from "./engine.wasm";
import { ERRORS, LIMITS, METHODS } from "./contract";
import type * as C from "../build/contract";

declare const RELEASE: string;

type Code = keyof typeof ERRORS;
type Method = keyof typeof METHODS;
type Failure = { ok: false; code: Code; message: string; details?: Record<string, unknown> };
type Outcome = { ok: true; value: unknown } | Failure;
type Actor = { kind: string; id: string; label: string };
type Context = {
  version: 1; issuedAt: number; organization: string; canvas: string; workbook: string;
  actor: Actor; role: string;
};
type Input = Record<string, unknown>;

interface Env {
  WORKBOOKS: DurableObjectNamespace<WorkbookObject>;
  HOST?: unknown;
}

const SIZE_LIMITS: Partial<Record<Code, keyof typeof LIMITS>> = {
  RequestTooLarge: "maxRequestBytes",
  BatchLimitExceeded: "maxEdits",
  ReadLimitExceeded: "maxReadCells",
  CellTooLong: "maxCellText",
  DeltaTooLarge: "maxDeltaBytes",
  ResultTooLarge: "maxResultBytes",
  FormulaNestingExceeded: "maxFormulaNesting",
  FormatAreaExceeded: "maxFormatCells",
};

function fail(code: Code, message?: string, details?: Record<string, unknown>): Failure {
  const limit = SIZE_LIMITS[code];
  if (limit) details = { limit, max: LIMITS[limit], ...details };
  const out: Failure = { ok: false, code, message: (message ?? ERRORS[code][1]).slice(0, 1000) || code };
  if (details) out.details = details;
  return out;
}

function unavailable(message = "the engine is unavailable; retrying is safe"): Failure {
  return fail("EngineUnavailable", message, { retryable: true });
}

/** A typed refusal carried out of nested code. */
class Refusal {
  constructor(readonly failure: Failure) {}
}

// ---------------------------------------------------------------------------
// Engine instances

type Api = {
  memory: WebAssembly.Memory;
  ck_session_version(): number;
  ck_alloc(bytes: number): number;
  ck_session(ptr: number, json: number, file: number): number;
  ck_out_ptr(): number;
};

const utf8 = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false });

/** Close a handle unused for this long when another session starts. */
const IDLE_MS = 60_000;

class Engine {
  private cause?: { error: unknown };
  /** The instance's exports, dropped once it is lost so its memory can be collected. */
  private api?: Api;
  /** Each open handle, the object that owns it, and when it was last used. */
  private readonly handles = new Map<string, { owner: WeakRef<object>; used: number }>();

  constructor() {
    this.api = new WebAssembly.Instance(wasmModule, {}).exports as unknown as Api;
    if (this.guard((api) => api.ck_session_version()) !== 1) throw new Error("expected session ABI 1");
  }

  get lost(): boolean {
    return this.cause !== undefined;
  }

  private guard<T>(f: (api: Api) => T): T {
    if (this.cause || !this.api) throw this.cause?.error ?? new Error("the engine instance is gone");
    try {
      return f(this.api);
    } catch (error) {
      this.cause = { error };
      this.api = undefined;
      this.handles.clear();
      throw error;
    }
  }

  /** One dispatch: raw response bytes, copied out of the instance. */
  raw(request: unknown, file?: Uint8Array): Uint8Array {
    return this.rawText(JSON.stringify(request), file);
  }

  /** One dispatch of request JSON text. */
  rawText(request: string, file?: Uint8Array): Uint8Array {
    const json = utf8.encode(request);
    const length = file?.length ?? 0;
    return this.guard((api) => {
      const ptr = api.ck_alloc(json.length + length) >>> 0;
      const view = new Uint8Array(api.memory.buffer);
      view.set(json, ptr);
      if (file) view.set(file, ptr + json.length);
      const size = api.ck_session(ptr, json.length, length) >>> 0;
      const out = api.ck_out_ptr() >>> 0;
      return new Uint8Array(api.memory.buffer, out, size).slice();
    });
  }

  /** One JSON dispatch: the `ok` payload, or a Refusal with the engine's code. */
  call(request: unknown, file?: Uint8Array): any {
    return this.parse(this.raw(request, file));
  }

  /** One dispatch of request JSON text: the `ok` payload, or a Refusal. */
  callText(request: string): any {
    return this.parse(this.rawText(request));
  }

  private parse(raw: Uint8Array): any {
    const response = JSON.parse(decoder.decode(raw));
    if (response && typeof response === "object" && "ok" in response) return response.ok;
    throw new Refusal(engineFailure(String(response?.error)));
  }

  /**
   * Start a session (create, open or restore) owned by `owner`. First the
   * handles of owners the runtime has collected, and handles unused for
   * IDLE_MS, are closed, so a long-lived isolate does not keep every
   * workbook it served. An owner whose handle was closed reopens (`owns`).
   */
  start(owner: object, request: unknown, file?: Uint8Array): { handle: string; base: unknown } {
    this.sweep();
    const started = this.call(request, file);
    this.handles.set(started.handle, { owner: new WeakRef(owner), used: Date.now() });
    return started;
  }

  /** Whether `handle` is open and owned by `owner`; marks it used. */
  owns(owner: object, handle: string): boolean {
    const entry = this.handles.get(handle);
    if (this.lost || entry?.owner.deref() !== owner) return false;
    entry.used = Date.now();
    return true;
  }

  /** Close one handle; nothing to free once the instance is lost or the handle is closed. */
  close(handle: string) {
    if (!this.handles.delete(handle) || this.lost) return;
    try {
      this.call({ op: "close", handle });
    } catch {
      // A trap here has marked the instance lost.
    }
  }

  private sweep() {
    const idle = Date.now() - IDLE_MS;
    for (const [handle, { owner, used }] of this.handles) {
      if (owner.deref() === undefined || used < idle) this.close(handle);
    }
  }
}

const PUBLIC_ENGINE_CODES = new Set<string>([
  "InvalidXlsx", "InvalidCsv", "ExportFailed", "MissingSheet", "InvalidReference", "MissingName", "AmbiguousName",
  "NonRangeName", "NotSingleCell", "InvalidEdit", "BatchLimitExceeded", "ReadLimitExceeded", "CellTooLong",
  "DeltaTooLarge", "FormulaNestingExceeded", "FormatAreaExceeded",
]);

function refusedFailure(p: { refused: string; reason?: string; message?: string }): Failure {
  if (p.refused === "InvalidStructure") return fail("InvalidStructure", "invalid structure: " + p.reason, { reason: p.reason });
  if (p.refused === "InvalidEdit" && p.message) return fail("InvalidEdit", "invalid edit: " + p.message);
  return engineFailure(p.refused);
}

function engineFailure(code: string): Failure {
  if (PUBLIC_ENGINE_CODES.has(code)) return fail(code as Code);
  return unavailable("unexpected engine refusal " + code.slice(0, 64));
}

let engine: Engine | undefined;
function liveEngine(): Engine {
  if (!engine || engine.lost) engine = new Engine();
  return engine;
}

// ---------------------------------------------------------------------------
// Helpers

const PART_BYTES = 4_000_000;
const WORKBOOK = /^wb_[0-9a-f]{32}$/;
const CONTROL = /[\u0000-\u001f\u007f]/;

function utf8Length(text: string): number {
  let bytes = text.length;
  for (let i = 0; i < text.length; i++) {
    const unit = text.charCodeAt(i);
    if (unit >= 0x80) bytes += unit < 0x800 || (unit >= 0xd800 && unit < 0xe000) ? 1 : 2;
  }
  return bytes;
}

function chunks(bytes: Uint8Array): ArrayBuffer[] {
  const parts: ArrayBuffer[] = [];
  for (let start = 0; start < bytes.length || parts.length === 0; start += PART_BYTES) {
    parts.push(bytes.slice(start, start + PART_BYTES).buffer);
  }
  return parts;
}

function join(parts: ArrayBuffer[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.byteLength, 0));
  let at = 0;
  for (const part of parts) {
    out.set(new Uint8Array(part), at);
    at += part.byteLength;
  }
  return out;
}

async function sha256(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function seed(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  let value = 0n;
  for (const byte of bytes) value = (value << 8n) | BigInt(byte);
  return (value & 0x7fff_ffff_ffff_ffffn).toString();
}

function isPlain(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function exactKeys(value: Record<string, unknown>, required: string[], optional: string[] = []): boolean {
  const keys = Object.keys(value);
  return required.every((k) => Object.hasOwn(value, k)) && keys.every((k) => required.includes(k) || optional.includes(k));
}

function goodText(value: unknown): boolean {
  return typeof value === "string" && value.length >= 1 && value.length <= 256 && !CONTROL.test(value);
}

type Host = {
  load?: { clock_ms: string; seed: string };
  edit?: { clock_ms: string; seed: string };
  m7_trace?: boolean;
  migrate?: string[];
};

function parseHost(text: unknown): Host {
  if (text === undefined) return {};
  if (typeof text !== "string") throw new Error("HOST must be a text binding");
  return JSON.parse(text) as Host;
}

// ---------------------------------------------------------------------------
// Validation (no storage)

function checkContext(ctx: unknown): Failure | undefined {
  const shape = fail("InvalidContext", "invalid caller context", { reason: "shape" });
  if (!isPlain(ctx)) return shape;
  const keys = ["version", "issuedAt", "organization", "canvas", "workbook", "actor", "role"];
  if (!exactKeys(ctx, keys)) return shape;
  if (ctx.version !== 1) return fail("InvalidContext", "unsupported context version", { reason: "version" });
  const actor = ctx.actor;
  if (!Number.isInteger(ctx.issuedAt) || !goodText(ctx.organization) || !goodText(ctx.canvas)
    || typeof ctx.workbook !== "string" || !WORKBOOK.test(ctx.workbook)
    || !isPlain(actor) || !exactKeys(actor, ["kind", "id", "label"])
    || !["person", "agent", "grant", "visitor", "system"].includes(actor.kind as string)
    || !goodText(actor.id) || !goodText(actor.label)
    || !["viewer", "participant", "editor", "manager", "system"].includes(ctx.role as string)) return shape;
  const now = Date.now();
  const issued = ctx.issuedAt as number;
  if (now - issued > LIMITS.contextMaxAgeMs) return fail("InvalidContext", "context is stale", { reason: "stale" });
  if (issued - now > LIMITS.contextMaxFutureMs) return fail("InvalidContext", "context is from the future", { reason: "future" });
  return undefined;
}

function checkInput(method: Method, input: unknown): Failure | undefined {
  const bad = (what: string) => fail("InvalidRequest", "invalid input: " + what);
  if (!isPlain(input)) return bad("expected a plain object");
  if (method !== "open") {
    let size: number;
    try {
      size = utf8Length(JSON.stringify(input) ?? "");
    } catch {
      return bad("not serializable");
    }
    if (size > LIMITS.maxRequestBytes) return fail("RequestTooLarge");
  }
  const optional = (key: string) => input[key] === undefined;
  switch (method) {
    case "create": case "destroy": case "head": case "verifyIntegrity":
      return exactKeys(input, []) ? undefined : bad("unexpected field");
    case "inspect": case "export":
      if (!exactKeys(input, [], ["at"])) return bad("unexpected field");
      return optional("at") || isDecimal(input.at) ? undefined : bad("at");
    case "changesSince":
      return exactKeys(input, ["tx"]) && isDecimal(input.tx) ? undefined : bad("tx");
    case "describe":
      if (!exactKeys(input, [], ["budget"])) return bad("unexpected field");
      return optional("budget") || (Number.isInteger(input.budget) && (input.budget as number) >= 1 && (input.budget as number) <= LIMITS.maxDescribeBudget) ? undefined : bad("budget");
    case "traceCell":
      return exactKeys(input, ["ref"]) && typeof input.ref === "string" ? undefined : bad("ref");
    case "revertTo":
      if (!exactKeys(input, ["requestId", "tx"], ["baseTx"])) return bad("expected requestId and tx");
      if (!Number.isSafeInteger(input.requestId) || (input.requestId as number) < 1) return bad("requestId");
      if (!isDecimal(input.tx)) return bad("tx");
      return optional("baseTx") || isDecimal(input.baseTx) ? undefined : bad("baseTx");
    case "open":
      if (!exactKeys(input, ["format", "bytes"])) return bad("expected format and bytes");
      if (input.format !== "xlsx" && input.format !== "csv") return bad("format");
      if (!(input.bytes instanceof Uint8Array) || Object.getPrototypeOf(input.bytes) !== Uint8Array.prototype) return bad("bytes");
      return undefined;
    case "resolve":
      return exactKeys(input, ["ref"]) && typeof input.ref === "string" ? undefined : bad("ref");
    case "read":
    case "lastEdited": {
      const extra = method === "read" ? ["limit", "formulas", "display", "formats", "spills", "at"] : ["limit"];
      if (!exactKeys(input, ["ref"], extra) || typeof input.ref !== "string") return bad("ref");
      if (!optional("limit") && !(Number.isInteger(input.limit) && (input.limit as number) >= 1 && (input.limit as number) <= LIMITS.maxReadCells)) return bad("limit");
      for (const flag of ["formulas", "display", "formats", "spills"]) {
        if (method === "read" && !optional(flag) && typeof input[flag] !== "boolean") return bad(flag);
      }
      if (method === "read" && !optional("at") && !isDecimal(input.at)) return bad("at");
      return undefined;
    }
    case "apply": {
      if (!exactKeys(input, ["requestId", "edits"], ["baseTx"])) return bad("expected requestId and edits");
      if (!optional("baseTx") && !isDecimal(input.baseTx)) return bad("baseTx");
      if (!Number.isSafeInteger(input.requestId) || (input.requestId as number) < 1) return bad("requestId");
      if (!Array.isArray(input.edits) || Object.getPrototypeOf(input.edits) !== Array.prototype) return bad("edits");
      for (let i = 0; i < input.edits.length; i++) {
        if (!(i in input.edits)) return bad("edits");
        const edit = input.edits[i];
        if (!checkEntry(edit)) return bad("edit");
      }
      if (input.edits.length > LIMITS.maxEdits) return fail("BatchLimitExceeded");
      return undefined;
    }
  }
}

function isDecimal(value: unknown): boolean {
  return typeof value === "string" && /^(0|[1-9][0-9]{0,15})$/.test(value) && Number.isSafeInteger(Number(value));
}

const isStr = (v: unknown) => typeof v === "string";
const isIndex = (v: unknown) => Number.isSafeInteger(v) && (v as number) >= 0;

function checkEntry(e: unknown): boolean {
  if (!isPlain(e)) return false;
  if (!Object.hasOwn(e, "op")) return exactKeys(e, ["ref", "input"]) && isStr(e.ref) && isStr(e.input);
  switch (e.op) {
    case "setFormat":
      return exactKeys(e, ["op", "ref", "format"]) && isStr(e.ref) && isStr(e.format)
        && [...(e.format as string)].length >= 1 && [...(e.format as string)].length <= 255;
    case "insertRows": case "deleteRows": case "insertColumns": case "deleteColumns":
      return exactKeys(e, ["op", "ref"]) && isStr(e.ref);
    case "addSheet":
      return exactKeys(e, ["op", "name"], ["index", "id"]) && isStr(e.name)
        && (e.index === undefined || isIndex(e.index))
        && (e.id === undefined || (Number.isInteger(e.id) && (e.id as number) >= 1 && (e.id as number) <= 65535));
    case "renameSheet":
      return exactKeys(e, ["op", "sheet", "name"]) && isStr(e.sheet) && isStr(e.name);
    case "deleteSheet":
      return exactKeys(e, ["op", "sheet"]) && isStr(e.sheet);
    case "moveSheet":
      return exactKeys(e, ["op", "sheet", "index"]) && isStr(e.sheet) && isIndex(e.index);
    case "defineName":
      return exactKeys(e, ["op", "name", "scope", "definition"]) && isStr(e.name) && (e.scope === null || isStr(e.scope)) && isStr(e.definition);
    case "deleteName":
      return exactKeys(e, ["op", "name", "scope"]) && isStr(e.name) && (e.scope === null || isStr(e.scope));
  }
  return false;
}

type Entry = Record<string, unknown>;

/** The entry with its keys in a fixed order (receipts compare the text). */
function normalize(e: Entry): Entry {
  if (!Object.hasOwn(e, "op")) return { ref: e.ref, input: e.input };
  const order = ["op", "ref", "input", "format", "sheet", "name", "index", "id", "scope", "definition"];
  const out: Entry = {};
  for (const k of order) if (e[k] !== undefined) out[k] = e[k];
  return out;
}

function columnName(col: number): string {
  let name = "";
  for (let c = col; c > 0; c = Math.floor((c - 1) / 26)) name = String.fromCharCode(65 + ((c - 1) % 26)) + name;
  return name;
}

async function dispatch(env: Env, method: Method, ctx: unknown, input: unknown): Promise<Outcome> {
  try {
    const context = checkContext(ctx);
    if (context) return context;
    const refused = checkInput(method, input);
    if (refused) return refused;
    const c = ctx as Context;
    if (METHODS[method].write && c.role === "viewer") return fail("RoleForbidden");
    const stub = env.WORKBOOKS.get(env.WORKBOOKS.idFromName(c.workbook));
    const outcome = await stub.call(method, c, input as Input);
    return outcome as Outcome;
  } catch (error) {
    return unavailable("the workbook object is unavailable: " + String((error as Error)?.message ?? error).slice(0, 200));
  }
}

// ---------------------------------------------------------------------------
// The entrypoint

type Reply<T> = Promise<C.Outcome<T>>;

export class Sheets extends WorkerEntrypoint<Env> implements C.SheetsContract {
  create(ctx: C.SheetContext, input: C.CreateInput): Reply<C.CreateValue> { return dispatch(this.env, "create", ctx, input) as Reply<C.CreateValue>; }
  open(ctx: C.SheetContext, input: C.OpenInput): Reply<C.OpenValue> { return dispatch(this.env, "open", ctx, input) as Reply<C.OpenValue>; }
  inspect(ctx: C.SheetContext, input: C.InspectInput): Reply<C.InspectValue> { return dispatch(this.env, "inspect", ctx, input) as Reply<C.InspectValue>; }
  resolve(ctx: C.SheetContext, input: C.ResolveInput): Reply<C.ResolveValue> { return dispatch(this.env, "resolve", ctx, input) as Reply<C.ResolveValue>; }
  read(ctx: C.SheetContext, input: C.ReadInput): Reply<C.ReadValue> { return dispatch(this.env, "read", ctx, input) as Reply<C.ReadValue>; }
  apply(ctx: C.SheetContext, input: C.ApplyInput): Reply<C.ApplyValue> { return dispatch(this.env, "apply", ctx, input) as Reply<C.ApplyValue>; }
  export(ctx: C.SheetContext, input: C.ExportInput): Reply<C.ExportValue> { return dispatch(this.env, "export", ctx, input) as Reply<C.ExportValue>; }
  lastEdited(ctx: C.SheetContext, input: C.LastEditedInput): Reply<C.LastEditedValue> { return dispatch(this.env, "lastEdited", ctx, input) as Reply<C.LastEditedValue>; }
  destroy(ctx: C.SheetContext, input: C.DestroyInput): Reply<C.DestroyValue> { return dispatch(this.env, "destroy", ctx, input) as Reply<C.DestroyValue>; }
  revertTo(ctx: C.SheetContext, input: C.RevertToInput): Reply<C.RevertToValue> { return dispatch(this.env, "revertTo", ctx, input) as Reply<C.RevertToValue>; }
  changesSince(ctx: C.SheetContext, input: C.ChangesSinceInput): Reply<C.ChangesSinceValue> { return dispatch(this.env, "changesSince", ctx, input) as Reply<C.ChangesSinceValue>; }
  head(ctx: C.SheetContext, input: C.HeadInput): Reply<C.HeadValue> { return dispatch(this.env, "head", ctx, input) as Reply<C.HeadValue>; }
  describe(ctx: C.SheetContext, input: C.DescribeInput): Reply<C.DescribeValue> { return dispatch(this.env, "describe", ctx, input) as Reply<C.DescribeValue>; }
  traceCell(ctx: C.SheetContext, input: C.TraceCellInput): Reply<C.TraceCellValue> { return dispatch(this.env, "traceCell", ctx, input) as Reply<C.TraceCellValue>; }
  verifyIntegrity(ctx: C.SheetContext, input: C.VerifyIntegrityInput): Reply<C.VerifyIntegrityValue> { return dispatch(this.env, "verifyIntegrity", ctx, input) as Reply<C.VerifyIntegrityValue>; }
}

// ---------------------------------------------------------------------------
// The Durable Object

type Meta = { organization: string; canvas: string; format: string; digest: string; value: string };
type Session = { engine: Engine; handle: string };
type Stone = { organization: string; canvas: string; workbook: string };

export class WorkbookObject extends DurableObject<Env> {
  private session?: Session;
  /** Journal rows committed (the head's seq). */
  private head = 0;
  /** The head of the newest stored snapshot, 0 if none. */
  private snapshotTx = 0;
  /** Whether this wake has consulted the tombstone registry. */
  private awake = false;
  /** EngineMismatch found by the open: answered to every call until the next wake. */
  private mismatch?: Failure;
  private readonly sql: SqlStorage;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
  }

  private host(): Host {
    return parseHost(this.env.HOST);
  }

  private trace(action: string, rid: number, tx: number) {
    if (this.host().m7_trace === true) console.log("M7 " + JSON.stringify({ action, state: { rid, tx } }));
  }

  private hasTable(name: string): boolean {
    return this.sql.exec("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", name).toArray().length > 0;
  }

  private meta(): Meta | undefined {
    if (!this.hasTable("meta")) return undefined;
    return this.sql.exec<Meta>("SELECT organization, canvas, format, digest, value FROM meta").toArray()[0];
  }

  private drop() {
    const session = this.session;
    this.session = undefined;
    session?.engine.close(session.handle);
  }

  async call(method: Method, ctx: Context, input: Input): Promise<Outcome> {
    return this.ctx.blockConcurrencyWhile(async () => {
      try {
        return await this.serve(method, ctx, input);
      } catch (error) {
        // A refusal leaves the open session as committed (apply and load drop it themselves).
        if (error instanceof Refusal) return error.failure;
        this.drop();
        // The failure may have cut a destroy short without resetting the object: check again.
        this.awake = false;
        return unavailable("unexpected failure: " + String((error as Error)?.message ?? error).slice(0, 200));
      }
    });
  }

  private tombstone(): { organization: string; canvas: string } | undefined {
    if (!this.hasTable("tombstone")) return undefined;
    return this.sql.exec<{ organization: string; canvas: string }>("SELECT organization, canvas FROM tombstone").toArray()[0];
  }

  private writeTombstone(ctx: Stone) {
    this.sql.exec("CREATE TABLE IF NOT EXISTS tombstone(organization TEXT NOT NULL, canvas TEXT NOT NULL, workbook TEXT NOT NULL)");
    this.sql.exec("DELETE FROM tombstone");
    this.sql.exec("INSERT INTO tombstone(organization, canvas, workbook) VALUES (?, ?, ?)", ctx.organization, ctx.canvas, ctx.workbook);
  }

  /** The registry object holding workbook `w`'s tombstone outside its own (erased) storage. */
  private registry(workbook: string) {
    return this.env.WORKBOOKS.get(this.env.WORKBOOKS.idFromName("tombstone:" + workbook));
  }

  /** Registry RPC: record a tombstone pin durably. */
  async markTombstone(ctx: Stone): Promise<void> {
    await this.ctx.blockConcurrencyWhile(async () => {
      if (!this.tombstone()) {
        this.ctx.storage.transactionSync(() => this.writeTombstone(ctx));
        await this.ctx.storage.sync();
      }
    });
  }

  /** Registry RPC: the recorded tombstone pin, if any. */
  async tombstonePin(): Promise<{ organization: string; canvas: string; workbook: string } | null> {
    if (!this.hasTable("tombstone")) return null;
    return this.sql.exec<{ organization: string; canvas: string; workbook: string }>(
      "SELECT organization, canvas, workbook FROM tombstone").toArray()[0] ?? null;
  }

  /**
   * A created workbook first records the intent to destroy it, then the
   * tombstone is made durable in the registry, then everything here is
   * erased and the local tombstone written last. A crash at any point after
   * the intent leaves the rest to the next wake (`wake`); a crash before it
   * leaves the workbook intact and the destroy unacknowledged.
   */
  private async destroy(pin: Stone, created: boolean): Promise<Outcome> {
    if (created && !this.hasTable("destroying")) {
      this.ctx.storage.transactionSync(() => {
        this.sql.exec("CREATE TABLE destroying(organization TEXT NOT NULL, canvas TEXT NOT NULL, workbook TEXT NOT NULL)");
        this.sql.exec("INSERT INTO destroying(organization, canvas, workbook) VALUES (?, ?, ?)", pin.organization, pin.canvas, pin.workbook);
      });
      await this.ctx.storage.sync();
    }
    await this.registry(pin.workbook).markTombstone(pin);
    await this.erase(pin);
    return { ok: true, value: { destroyed: true } };
  }

  /** deleteAll() (no freed page keeps a byte of the workbook), then the local tombstone. */
  private async erase(pin: Stone) {
    this.drop();
    this.head = 0;
    this.snapshotTx = 0;
    this.mismatch = undefined;
    await this.ctx.storage.deleteAll();
    this.ctx.storage.transactionSync(() => this.writeTombstone(pin));
    await this.ctx.storage.sync();
  }

  /**
   * Once per wake: finish a destroy that a crash cut short. A created
   * workbook carries its own intent row; an empty object (never created, or
   * erased before its local tombstone) asks its registry. Only this object
   * writes its registry, and it serves one call at a time, so one check per
   * wake is enough, and a live workbook pays no registry call.
   */
  private async wake(workbook: string) {
    if (this.awake) return;
    if (!this.tombstone()) {
      const [intent] = this.hasTable("destroying")
        ? this.sql.exec<Stone>("SELECT organization, canvas, workbook FROM destroying").toArray() : [];
      if (intent) {
        await this.destroy({ organization: intent.organization, canvas: intent.canvas, workbook: intent.workbook }, true);
      } else if (!this.meta()) {
        const remote = await this.registry(workbook).tombstonePin();
        if (remote) await this.erase({ organization: remote.organization, canvas: remote.canvas, workbook: remote.workbook });
      }
    }
    this.awake = true;
  }

  private async serve(method: Method, ctx: Context, input: Input): Promise<Outcome> {
    await this.wake(ctx.workbook);
    const stone = this.tombstone();
    if (stone) {
      if (stone.organization !== ctx.organization || stone.canvas !== ctx.canvas) {
        return fail("TenantMismatch", "the workbook belongs to another tenant");
      }
      if (method === "destroy") return { ok: true, value: { destroyed: true } };
      return fail("Deleted");
    }
    const meta = this.meta();
    if (meta && (meta.organization !== ctx.organization || meta.canvas !== ctx.canvas)) {
      return fail("TenantMismatch", "the workbook belongs to another tenant");
    }
    if (method === "destroy") {
      return this.destroy({ organization: ctx.organization, canvas: ctx.canvas, workbook: ctx.workbook }, meta !== undefined);
    }
    if (method === "create" || method === "open") {
      const format = method === "create" ? "empty" : (input.format as string);
      const bytes = method === "create" ? new Uint8Array() : (input.bytes as Uint8Array);
      const digest = await sha256(bytes);
      if (meta) {
        await this.ensureOpen();
        if (meta.format === format && meta.digest === digest) return { ok: true, value: JSON.parse(meta.value) };
        return fail("WorkbookExists");
      }
      return this.load(ctx, format, bytes, digest);
    }
    if (!meta) return fail("WorkbookNotFound");
    if (method === "head") {
      if (this.mismatch) return this.mismatch;
      const id = this.sql.exec<{ engine: string; tx: number; value_digest: string }>("SELECT engine, tx, value_digest FROM identity").one();
      return this.sized({ tx: String(id.tx - 1), digest: id.value_digest, engine: id.engine });
    }
    const session = await this.ensureOpen();
    const tx = String(this.head - 1);
    if (input.at !== undefined && (method === "read" || method === "inspect" || method === "export")) {
      const at = Number(input.at);
      if (at > this.head - 1) return fail("InvalidRequest", "at is past the head");
      if (at < this.head - 1) {
        const past = this.pastHandle(at);
        try {
          return await this.serveRead(method, { engine: session.engine, handle: past }, tx, input);
        } finally {
          session.engine.close(past);
        }
      }
    }
    switch (method) {
      case "inspect": case "read": case "export":
        return this.serveRead(method, session, tx, input);
      case "changesSince":
        return this.changesSince(input);
      case "describe": {
        const budget = (input.budget as number | undefined) ?? 4000;
        const p = session.engine.call({ op: "describe", handle: session.handle, budget });
        if (p.refused) {
          const d = p.details ?? {};
          return fail("BudgetUnverified", undefined, { budget, upperBoundBytes: d.upper_bound_bytes ?? d.required });
        }
        return this.sized({ tx, catalogue: JSON.parse(p.catalogue) });
      }
      case "traceCell": {
        const p = session.engine.call({ op: "trace", handle: session.handle, ref: input.ref });
        if (p.refused) return fail("InvalidRequest", String(p.message ?? "the lineage is not exact"));
        return this.sized({ tx, proof: p.proof });
      }
      case "verifyIntegrity": {
        const p = session.engine.call({ op: "integrity", handle: session.handle });
        return this.sized({ tx, flags: p.flags });
      }
      case "revertTo":
        return this.revertTo(session, ctx, input);
    }
    switch (method) {
      case "resolve": {
        const p = session.engine.call({ op: "resolve", handle: session.handle, ref: input.ref });
        return this.sized({ sheet_id: p.sheet_id, top: p.top, left: p.left, bottom: p.bottom, right: p.right, canonical: p.canonical });
      }
      case "lastEdited":
        return this.lastEdited(session, tx, input);
      case "apply":
        return this.apply(session, ctx, input);
    }
    return fail("InvalidRequest");
  }

  private async serveRead(method: Method, session: Session, tx: string, input: Input): Promise<Outcome> {
    switch (method) {
      case "inspect": {
        const payload = session.engine.call({ op: "inspect", handle: session.handle });
        return this.sized({ tx, sheets: payload.sheets, names: payload.names });
      }
      case "read": {
        const flags = { formulas: input.formulas === true, display: input.display === true, formats: input.formats === true, spills: input.spills === true };
        const p = session.engine.call({ op: "read", handle: session.handle, ref: input.ref,
          limit: input.limit ?? LIMITS.maxReadCells, ...flags });
        const value: Record<string, unknown> = { tx, rows: p.rows, cols: p.cols, values: p.values };
        if (flags.formulas) value.formulas = p.formulas;
        if (flags.display) value.display = p.display;
        if (flags.formats) value.formats = p.formats;
        if (flags.spills) value.spills = p.spills;
        return this.sized(value);
      }
      default: {
        const bytes = session.engine.raw({ op: "export", handle: session.handle });
        if (!(bytes[0] === 0x50 && bytes[1] === 0x4b)) {
          const response = JSON.parse(decoder.decode(bytes));
          return engineFailure(String(response?.error));
        }
        const size = utf8Length(JSON.stringify({ tx, bytes: "" })) - 2 + bytes.length;
        if (size > LIMITS.maxResultBytes) return fail("ResultTooLarge");
        return { ok: true, value: { tx, bytes } };
      }
    }
  }

  /** A temporary session replayed to transaction `tx` (journal rows 1..tx+1); the caller closes it. */
  private pastHandle(tx: number): string {
    const base = JSON.parse(this.sql.exec<{ delta: string }>("SELECT delta FROM journal WHERE seq = 1").one().delta);
    const file = base.kind === "empty" ? undefined
      : join(this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM base_parts ORDER BY part").toArray().map((p) => p.bytes));
    const restored = this.fromSnapshot(base, file, tx + 1);
    const engine = restored.session?.engine ?? liveEngine();
    const handle = restored.session?.handle ?? engine.start(this, { op: "restore", base, deltas: [] }, file).handle;
    try {
      const prefix = '{"op":"replay","handle":' + JSON.stringify(handle) + ',"delta":';
      for (const row of this.sql.exec<{ delta: string }>("SELECT delta FROM journal WHERE seq > ? AND seq <= ? ORDER BY seq", restored.from, tx + 1)) {
        engine.callText(prefix + row.delta + "}");
      }
    } catch (error) {
      engine.close(handle);
      throw error;
    }
    return handle;
  }

  private changesSince(input: Input): Outcome {
    const since = Number(input.tx);
    const headTx = this.head - 1;
    if (since > headTx) return fail("InvalidRequest", "tx is past the head");
    const unavailable = (reason: string) => fail("ChangesUnavailable", undefined, { headTx: String(headTx), reason });
    if (headTx - since > LIMITS.maxChangesSinceTx) return unavailable("gap");
    const rows = this.hasTable("changes")
      ? this.sql.exec<{ seq: number; cells: number }>("SELECT seq, cells FROM changes WHERE seq > ? AND part = 0 ORDER BY seq", since + 1).toArray()
      : [];
    if (rows.length !== headTx - since) return unavailable("release");
    let cells = 0;
    for (const row of rows) {
      if (row.cells < 0) return unavailable("size");
      cells += row.cells;
    }
    if (cells > LIMITS.maxChangeCells) return unavailable("size");
    const changes = rows.map((row) => JSON.parse(decoder.decode(join(this.sql.exec<{ data: ArrayBuffer }>(
      "SELECT data FROM changes WHERE seq = ? ORDER BY part", row.seq).toArray().map((p) => p.data)))));
    return this.sized({ tx: String(headTx), changes });
  }

  /** The sheet catalog of the head, by ID. */
  private tabNames(session: Session): Map<number, string> {
    const p = session.engine.call({ op: "inspect", handle: session.handle });
    return new Map((p.sheets as [number, string][]).map(([id, name]) => [id, name]));
  }

  /** M11 §5: Conflict when a transaction after `base` touched structure, or a cell this write targets. */
  private conflict(session: Session, base: number, entries: Entry[]): Failure | undefined {
    if (base >= this.head - 1) return undefined;
    const after = base + 1;
    const structuralWrite = entries.some((e) => e.op !== undefined && e.op !== "setFormat");
    const structural = this.hasTable("structs")
      && this.sql.exec("SELECT 1 FROM structs WHERE seq > ? LIMIT 1", after).toArray().length > 0;
    const found = new Map<string, [number, number, number]>();
    if (!structuralWrite) {
      for (const e of entries) {
        let r: { sheet_id: number; top: number; left: number; bottom: number; right: number };
        try {
          r = session.engine.call({ op: "resolve", handle: session.handle, ref: e.ref });
        } catch (error) {
          if (error instanceof Refusal) continue;
          throw error;
        }
        for (const c of this.sql.exec<{ sheet_id: number; row: number; col: number }>(
          "SELECT sheet_id, row, col FROM cells WHERE sheet_id = ? AND row BETWEEN ? AND ? AND col BETWEEN ? AND ? AND seq > ?",
          r.sheet_id, r.top, r.bottom, r.left, r.right, after)) {
          found.set(c.sheet_id + ":" + c.row + ":" + c.col, [c.sheet_id, c.row, c.col]);
        }
      }
    }
    if (!structural && !structuralWrite && found.size === 0) return undefined;
    const names = this.tabNames(session);
    const cells = [...found.values()].sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]).slice(0, LIMITS.maxConflictCells)
      .map(([s, r, c]) => "'" + (names.get(s) ?? "").replace(/'/g, "''") + "'!$" + columnName(c) + "$" + r);
    return fail("Conflict", "the workbook changed since baseTx", { headTx: String(this.head - 1), cells, structural });
  }

  private async revertTo(session: Session, ctx: Context, input: Input): Promise<Outcome> {
    const rid = input.requestId as number;
    const editsText = JSON.stringify({ revertTo: input.tx, baseTx: input.baseTx ?? null });
    const stored = this.receipt(rid);
    if (stored) {
      if (stored.edits !== editsText) return fail("RequestMismatch");
      return { ok: true, value: JSON.parse(stored.result) };
    }
    const target = Number(input.tx);
    if (target > this.head - 1) return fail("InvalidRequest", "tx is past the head");
    if (input.baseTx !== undefined && Number(input.baseTx) > this.head - 1) return fail("InvalidRequest", "baseTx is past the head");
    const past = this.pastHandle(target);
    let entries: Entry[];
    try {
      entries = session.engine.call({ op: "transition", handle: session.handle, target: past });
    } finally {
      session.engine.close(past);
    }
    if (input.baseTx !== undefined) {
      const refused = this.conflict(session, Number(input.baseTx), entries);
      if (refused) return refused;
    }
    return this.commit(session, ctx, rid, editsText, entries, true);
  }

  private sized(value: unknown): Outcome {
    if (utf8Length(JSON.stringify(value)) > LIMITS.maxResultBytes) return fail("ResultTooLarge");
    return { ok: true, value };
  }

  private lastEdited(session: Session, tx: string, input: Input): Outcome {
    const where = session.engine.call({ op: "resolve", handle: session.handle, ref: input.ref });
    const shape = session.engine.call({ op: "read", handle: session.handle, ref: input.ref,
      limit: input.limit ?? LIMITS.maxReadCells, formulas: false });
    const rows: number = shape.rows;
    const cols: number = shape.cols;
    const cells: unknown[][] = Array.from({ length: rows }, () => new Array(cols).fill(null));
    if (rows > 0 && cols > 0) {
      const found = this.sql.exec<{ row: number; col: number; seq: number; clock_ms: string; actor: string }>(
        "SELECT c.row AS row, c.col AS col, c.seq AS seq, j.clock_ms AS clock_ms, j.actor AS actor FROM cells c JOIN journal j ON j.seq = c.seq WHERE c.sheet_id = ? AND c.row BETWEEN ? AND ? AND c.col BETWEEN ? AND ?",
        where.sheet_id, where.top, where.top + rows - 1, where.left, where.left + cols - 1,
      ).toArray();
      for (const cell of found) {
        cells[cell.row - where.top][cell.col - where.left] = { tx: String(cell.seq - 1), clock_ms: cell.clock_ms, actor: JSON.parse(cell.actor) };
      }
    }
    return this.sized({ tx, rows, cols, cells });
  }

  // -- loading and replay ---------------------------------------------------

  private async load(ctx: Context, format: string, bytes: Uint8Array, digest: string): Promise<Outcome> {
    const host = this.host();
    const clock = host.load?.clock_ms ?? String(Date.now());
    const entropy = host.load?.seed ?? seed();
    const engine = liveEngine();
    const request: Record<string, unknown> = { op: format === "empty" ? "create" : "open", clock_ms: clock, seed: entropy };
    if (format === "csv") request.format = "csv";
    const started = engine.start(this, request, format === "empty" ? undefined : bytes);
    const session = { engine, handle: started.handle };
    this.drop();
    this.session = session;
    this.trace("LoadApply", 0, 1);
    try {
      await this.commitLoad(ctx, session, format, bytes, digest, clock, started.base);
    } catch (error) {
      this.drop();
      throw error;
    }
    this.head = 1;
    this.snapshotTx = 0;
    this.trace("LoadAppend", 0, 1);
    return { ok: true, value: { tx: "0", engine: RELEASE } };
  }

  private async commitLoad(ctx: Context, session: Session, format: string, bytes: Uint8Array, digest: string,
    clock: string, base: unknown) {
    const { engine } = session;
    const value = JSON.stringify({ tx: "0", engine: RELEASE });
    const cells: [number, number, number][] = engine.call({ op: "cells", handle: session.handle });
    const valueDigest: string = engine.call({ op: "digest", handle: session.handle });
    const actor = JSON.stringify(ctx.actor);
    this.ctx.storage.transactionSync(() => {
      this.createTables();
      this.sql.exec("INSERT INTO meta(organization, canvas, workbook, format, digest, value) VALUES (?, ?, ?, ?, ?, ?)",
        ctx.organization, ctx.canvas, ctx.workbook, format, digest, value);
      this.sql.exec("INSERT INTO journal(seq, delta, actor, clock_ms) VALUES (1, ?, ?, ?)", JSON.stringify(base), actor, clock);
      if (format !== "empty") chunks(bytes).forEach((part, i) => this.sql.exec("INSERT INTO base_parts(part, bytes) VALUES (?, ?)", i, part));
      for (const [s, r, c] of cells) this.sql.exec("INSERT INTO cells(sheet_id, row, col, seq) VALUES (?, ?, ?, 1)", s, r, c);
      this.writeIdentity(1, valueDigest);
    });
    await this.ctx.storage.sync();
  }

  private createTables() {
    for (const statement of [
      "CREATE TABLE IF NOT EXISTS meta(organization TEXT NOT NULL, canvas TEXT NOT NULL, workbook TEXT NOT NULL, format TEXT NOT NULL, digest TEXT NOT NULL, value TEXT NOT NULL)",
      "CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL, actor TEXT NOT NULL, clock_ms TEXT NOT NULL)",
      "CREATE TABLE IF NOT EXISTS base_parts(part INTEGER PRIMARY KEY, bytes BLOB NOT NULL)",
      "CREATE TABLE IF NOT EXISTS receipts(request_id INTEGER PRIMARY KEY, tx INTEGER NOT NULL UNIQUE REFERENCES journal(seq), edits TEXT NOT NULL, result TEXT NOT NULL)",
      "CREATE TABLE IF NOT EXISTS receipt_parts(request_id INTEGER NOT NULL REFERENCES receipts(request_id), part INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY (request_id, part))",
      "CREATE TABLE IF NOT EXISTS cells(sheet_id INTEGER NOT NULL, row INTEGER NOT NULL, col INTEGER NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY (sheet_id, row, col)) WITHOUT ROWID",
      "CREATE TABLE IF NOT EXISTS identity(engine TEXT NOT NULL, tx INTEGER NOT NULL, value_digest TEXT NOT NULL)",
      "CREATE TABLE IF NOT EXISTS snapshots(tx INTEGER PRIMARY KEY, parts INTEGER NOT NULL, value_digest TEXT NOT NULL, engine TEXT NOT NULL)",
      "CREATE TABLE IF NOT EXISTS snapshot_parts(tx INTEGER NOT NULL, part INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY (tx, part))",
      "CREATE TABLE IF NOT EXISTS changes(seq INTEGER NOT NULL, part INTEGER NOT NULL, cells INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY (seq, part))",
      "CREATE TABLE IF NOT EXISTS structs(seq INTEGER PRIMARY KEY)",
      "CREATE TABLE IF NOT EXISTS migrations(seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, at_tx INTEGER NOT NULL, before_digest TEXT NOT NULL, after_digest TEXT NOT NULL, engine TEXT NOT NULL)",
    ]) this.sql.exec(statement);
  }

  private writeIdentity(tx: number, valueDigest: string) {
    this.sql.exec("DELETE FROM identity");
    this.sql.exec("INSERT INTO identity(engine, tx, value_digest) VALUES (?, ?, ?)", RELEASE, tx, valueDigest);
  }

  /**
   * The open session, or a cold open: the newest snapshot of this release
   * that reproduces its digest plus the journal rows after it, else the base
   * plus every row. Rows stream from SQLite one at a time and go to the
   * engine as their stored text, which checks each row's tx and base.
   */
  private async ensureOpen(): Promise<Session> {
    if (this.mismatch) throw new Refusal(this.mismatch);
    if (this.session && this.session.engine.owns(this, this.session.handle)) return this.session;
    this.session = undefined;
    const count = this.sql.exec<{ n: number; first: number | null; last: number | null }>(
      "SELECT count(*) AS n, min(seq) AS first, max(seq) AS last FROM journal").one();
    const head = count.n;
    if (head < 1 || count.first !== 1 || count.last !== head) throw new Error("the journal is not contiguous from 1");
    const base = JSON.parse(this.sql.exec<{ delta: string }>("SELECT delta FROM journal WHERE seq = 1").one().delta);
    const file = base.kind === "empty" ? undefined
      : join(this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM base_parts ORDER BY part").toArray().map((p) => p.bytes));
    const recorded = this.sql.exec<{ value_digest: string }>("SELECT value_digest FROM identity").toArray()[0]?.value_digest;
    let { session, from } = this.fromSnapshot(base, file, head);
    if (!session) {
      const engine = liveEngine();
      session = { engine, handle: engine.start(this, { op: "restore", base, deltas: [] }, file).handle };
    }
    try {
      const prefix = '{"op":"replay","handle":' + JSON.stringify(session.handle) + ',"delta":';
      for (const row of this.sql.exec<{ delta: string }>("SELECT delta FROM journal WHERE seq > ? ORDER BY seq", from)) {
        session.engine.callText(prefix + row.delta + "}");
      }
      const value: string = session.engine.call({ op: "digest", handle: session.handle });
      if (recorded !== undefined && value !== recorded) {
        if (!this.host().migrate?.includes("engine")) {
          this.mismatch = fail("EngineMismatch", "this engine cannot reproduce the recorded value digest", { retryable: true });
          throw new Refusal(this.mismatch);
        }
        this.ctx.storage.transactionSync(() => {
          this.sql.exec("INSERT INTO migrations(kind, at_tx, before_digest, after_digest, engine) VALUES ('engine', ?, ?, ?, ?)",
            head, recorded, value, RELEASE);
          this.sql.exec("DELETE FROM snapshot_parts");
          this.sql.exec("DELETE FROM snapshots");
          this.writeIdentity(head, value);
        });
        await this.ctx.storage.sync();
        from = 0;
      }
    } catch (error) {
      session.engine.close(session.handle);
      throw error;
    }
    this.head = head;
    this.snapshotTx = from > 1 ? from : 0;
    this.session = session;
    this.trace("Restart", 0, head);
    return session;
  }

  /** The newest snapshot of this release at or before journal row `last`, restored, or no session. */
  private fromSnapshot(base: unknown, file: Uint8Array | undefined, last: number): { session?: Session; from: number } {
    const [snapshot] = this.sql.exec<{ tx: number; parts: number; value_digest: string }>(
      "SELECT tx, parts, value_digest FROM snapshots WHERE engine = ? ORDER BY tx DESC LIMIT 1", RELEASE).toArray();
    if (!snapshot || snapshot.tx < 1 || snapshot.tx > last) return { from: 1 };
    const parts = this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM snapshot_parts WHERE tx = ? ORDER BY part", snapshot.tx).toArray();
    if (parts.length !== snapshot.parts) return { from: 1 };
    const engine = liveEngine();
    let handle: string | undefined;
    try {
      const checkpoint = decoder.decode(join(parts.map((p) => p.bytes)));
      handle = engine.start(this, { op: "restore", base, deltas: [], checkpoint }, file).handle;
      if (engine.call({ op: "digest", handle }) === snapshot.value_digest) return { session: { engine, handle }, from: snapshot.tx };
    } catch (error) {
      // A damaged snapshot is ignored; a trap it caused lost only that instance.
      if (!engine.lost && !(error instanceof Refusal) && !(error instanceof SyntaxError) && !(error instanceof TypeError)) {
        if (handle !== undefined) engine.close(handle);
        throw error;
      }
    }
    if (handle !== undefined) engine.close(handle);
    return { from: 1 };
  }

  // -- apply ------------------------------------------------------------------

  private receipt(rid: number): { tx: number; edits: string; result: string } | undefined {
    if (!this.hasTable("receipts")) return undefined;
    const [row] = this.sql.exec<{ tx: number; edits: string; result: string }>(
      "SELECT tx, edits, result FROM receipts WHERE request_id = ?", rid).toArray();
    if (!row) return undefined;
    if (row.result === "") {
      const parts = this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM receipt_parts WHERE request_id = ? ORDER BY part", rid).toArray();
      row.result = new TextDecoder().decode(join(parts.map((p) => p.bytes)));
    }
    return row;
  }

  private async apply(session: Session, ctx: Context, input: Input): Promise<Outcome> {
    const rid = input.requestId as number;
    const entries = (input.edits as Entry[]).map(normalize);
    const cellOnly = entries.every((e) => e.op === undefined);
    const editsText = cellOnly && input.baseTx === undefined ? JSON.stringify(entries)
      : JSON.stringify({ edits: entries, baseTx: input.baseTx ?? null });
    const stored = this.receipt(rid);
    if (stored) {
      if (stored.edits !== editsText) return fail("RequestMismatch");
      this.trace("Reuse", rid, stored.tx);
      this.trace("Ack", rid, stored.tx);
      return { ok: true, value: JSON.parse(stored.result) };
    }
    if (input.baseTx !== undefined) {
      const base = Number(input.baseTx);
      if (base > this.head - 1) return fail("InvalidRequest", "baseTx is past the head");
      const refused = this.conflict(session, base, entries);
      if (refused) return refused;
    }
    return this.commit(session, ctx, rid, editsText, entries, false);
  }

  private async commit(session: Session, ctx: Context, rid: number, editsText: string, entries: Entry[], unbounded: boolean): Promise<Outcome> {
    const host = this.host();
    const clock = host.edit?.clock_ms ?? String(Date.now());
    const entropy = host.edit?.seed ?? seed();
    const raw = session.engine.raw({ op: "apply2", handle: session.handle, clock_ms: clock, seed: entropy, entries, unbounded });
    const text = decoder.decode(raw);
    const response = JSON.parse(text);
    if (!response || !("ok" in response)) return engineFailure(String(response?.error));
    const p = response.ok;
    if (p.refused) return refusedFailure(p);
    // The engine has applied the edits: until the commit is durable, any failure discards the session.
    try {
      const seq = this.head + 1;
      if (p.diff.tx_id !== String(seq - 1)) throw new Error("the engine's head is not the journal's");
      const value = { tx: p.diff.tx_id as string, diff: p.diff, previous: p.previous, changes: p.changes };
      let result = JSON.stringify(value);
      if (utf8Length(result) > LIMITS.maxResultBytes && p.changes.cells !== null) {
        // M11 §4: a value over the limit degrades its change data to truncated, then drops previous.
        const { cells: _cells, ...rest } = p.changes;
        p.changes = { ...rest, cells: null, truncated: true };
        value.changes = p.changes;
        result = JSON.stringify(value);
      }
      if (utf8Length(result) > LIMITS.maxResultBytes && value.previous !== null) {
        value.previous = null;
        result = JSON.stringify(value);
      }
      if (utf8Length(result) > LIMITS.maxResultBytes) {
        this.drop();
        return fail("ResultTooLarge");
      }
      this.trace("Apply", rid, seq);
      const delta = JSON.stringify(p.delta);
      const changesText = JSON.stringify(p.changes);
      const touched = p.touched as [number, number, number][];
      const structure = p.changes.structure as { op: string; sheet_id: number; at?: number; count?: number }[];
      const valueDigest: string = session.engine.call({ op: "digest", handle: session.handle });
      const snapshot = seq - this.snapshotTx >= LIMITS.snapshotEvery
        ? utf8.encode(session.engine.call({ op: "checkpoint", handle: session.handle, clock_ms: clock, seed: entropy }) as string)
        : undefined;
      const actor = JSON.stringify(ctx.actor);
      this.ctx.storage.transactionSync(() => {
        this.createTables();
        this.sql.exec("INSERT INTO journal(seq, delta, actor, clock_ms) VALUES (?, ?, ?, ?)", seq, delta, actor, clock);
        if (utf8Length(result) <= PART_BYTES) {
          this.sql.exec("INSERT INTO receipts(request_id, tx, edits, result) VALUES (?, ?, ?, ?)", rid, seq, editsText, result);
        } else {
          this.sql.exec("INSERT INTO receipts(request_id, tx, edits, result) VALUES (?, ?, ?, '')", rid, seq, editsText);
          chunks(utf8.encode(result)).forEach((part, i) =>
            this.sql.exec("INSERT INTO receipt_parts(request_id, part, bytes) VALUES (?, ?, ?)", rid, i, part));
        }
        for (const st of structure) this.shiftCells(st);
        for (const [s, r, c] of touched) {
          this.sql.exec("INSERT INTO cells(sheet_id, row, col, seq) VALUES (?, ?, ?, ?) ON CONFLICT(sheet_id, row, col) DO UPDATE SET seq = excluded.seq", s, r, c, seq);
        }
        const changedCells = p.changes.cells === null ? -1 : p.changes.cells.length;
        chunks(utf8.encode(changesText)).forEach((part, i) =>
          this.sql.exec("INSERT INTO changes(seq, part, cells, data) VALUES (?, ?, ?, ?)", seq, i, changedCells, part));
        if (p.structural) this.sql.exec("INSERT INTO structs(seq) VALUES (?)", seq);
        this.writeIdentity(seq, valueDigest);
        if (snapshot) {
          const parts = chunks(snapshot);
          this.sql.exec("DELETE FROM snapshot_parts");
          this.sql.exec("DELETE FROM snapshots");
          this.sql.exec("INSERT INTO snapshots(tx, parts, value_digest, engine) VALUES (?, ?, ?, ?)", seq, parts.length, valueDigest, RELEASE);
          parts.forEach((part, i) => this.sql.exec("INSERT INTO snapshot_parts(tx, part, bytes) VALUES (?, ?, ?)", seq, i, part));
        }
      });
      await this.ctx.storage.sync();
      this.head = seq;
      this.trace("JournalAppend", rid, seq);
      if (snapshot) {
        this.snapshotTx = seq;
        this.trace("Snapshot", 0, seq);
      }
      this.trace("Ack", rid, seq);
      return { ok: true, value: JSON.parse(result) };
    } catch (error) {
      this.drop();
      throw error;
    }
  }

  /** Moves the provenance rows the way a structural change moved their cells. */
  private shiftCells(st: { op: string; sheet_id: number; at?: number; count?: number }) {
    const at = st.at ?? 0;
    const n = st.count ?? 0;
    const line = st.op.endsWith("Rows") ? "row" : "col";
    switch (st.op) {
      case "deleteSheet":
        this.sql.exec("DELETE FROM cells WHERE sheet_id = ?", st.sheet_id);
        return;
      case "insertRows": case "insertColumns":
        this.sql.exec(`UPDATE cells SET ${line} = -(${line} + ?) WHERE sheet_id = ? AND ${line} >= ?`, n, st.sheet_id, at);
        break;
      case "deleteRows": case "deleteColumns":
        this.sql.exec(`DELETE FROM cells WHERE sheet_id = ? AND ${line} BETWEEN ? AND ?`, st.sheet_id, at, at + n - 1);
        this.sql.exec(`UPDATE cells SET ${line} = -(${line} - ?) WHERE sheet_id = ? AND ${line} >= ?`, n, st.sheet_id, at + n);
        break;
      default:
        return;
    }
    this.sql.exec(`UPDATE cells SET ${line} = -${line} WHERE ${line} < 0`);
  }
}

export default {
  async fetch(): Promise<Response> {
    return new Response("not found", { status: 404 });
  },
} satisfies ExportedHandler<Env>;
