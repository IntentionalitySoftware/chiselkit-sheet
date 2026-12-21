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
/** DAV-25 decision B: the value digest this release records, kept per block of 64 rows (sheets/worker/RELEASES.md). */
const DIGEST_VERSION = 2;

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
  if (p.refused === "InvalidCsv" && p.reason) return fail("InvalidCsv", "invalid CSV: " + p.reason, { reason: p.reason });
  if (p.refused === "InvalidEdit" && p.message) return fail("InvalidEdit", "invalid edit: " + p.message);
  return engineFailure(p.refused);
}

function engineFailure(code: string): Failure {
  if (code === "InvalidTimeZone") return fail("InvalidRequest", "invalid input: timeZone");
  if (code === "ImportTooLarge") return tooLarge("ImportTooLarge", "maxImportExpandedBytes");
  if (PUBLIC_ENGINE_CODES.has(code)) return fail(code as Code);
  return unavailable("unexpected engine refusal " + code.slice(0, 64));
}

type Counts = { cells: number; formulaCells: number; sheets: number };

function tooLarge(code: "ImportTooLarge" | "WorkbookTooLarge", limit: keyof typeof LIMITS): Failure {
  return fail(code, undefined, { limit, max: LIMITS[limit] });
}

/** M12 §7: the first limit a write passes, growing a count past it; undefined within. */
function overLimit(before: Counts | undefined, after: Counts): Failure | undefined {
  for (const [limit, field] of [["maxSheets", "sheets"], ["maxFormulaCells", "formulaCells"], ["maxCells", "cells"]] as const) {
    if (after[field] > LIMITS[limit] && after[field] > (before?.[field] ?? 0)) return tooLarge("WorkbookTooLarge", limit);
  }
  return undefined;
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
      size = utf8Length(JSON.stringify(method === "importCsv" ? { ...input, bytes: null } : input) ?? "");
    } catch {
      return bad("not serializable");
    }
    if (size > LIMITS.maxRequestBytes) return fail("RequestTooLarge");
  }
  const optional = (key: string) => input[key] === undefined;
  const isBytes = (v: unknown) => v instanceof Uint8Array && Object.getPrototypeOf(v) === Uint8Array.prototype;
  const isRid = (v: unknown) => Number.isSafeInteger(v) && (v as number) >= 1;
  const badLimit = () => !optional("diffLimit")
    && !(Number.isInteger(input.diffLimit) && (input.diffLimit as number) >= 0 && (input.diffLimit as number) <= LIMITS.maxChangeCells);
  const tooBig = () => (input.bytes as Uint8Array).length > LIMITS.maxImportBytes ? tooLarge("ImportTooLarge", "maxImportBytes") : undefined;
  switch (method) {
    case "destroy": case "head": case "verifyIntegrity": case "stats":
      return exactKeys(input, []) ? undefined : bad("unexpected field");
    case "create":
      if (!exactKeys(input, [], ["timeZone"])) return bad("unexpected field");
      return optional("timeZone") || typeof input.timeZone === "string" ? undefined : bad("timeZone");
    case "digest":
      return exactKeys(input, ["at"]) && isDecimal(input.at) ? undefined : bad("at");
    case "inspect": case "export":
      if (!exactKeys(input, [], method === "inspect" ? ["at", "settings"] : ["at"])) return bad("unexpected field");
      if (!optional("settings") && typeof input.settings !== "boolean") return bad("settings");
      return optional("at") || isDecimal(input.at) ? undefined : bad("at");
    case "fork":
      if (!exactKeys(input, ["requestId", "target"], ["at"])) return bad("expected requestId and target");
      if (!isRid(input.requestId)) return bad("requestId");
      return optional("at") || isDecimal(input.at) ? undefined : bad("at");
    case "importCsv":
      if (!exactKeys(input, ["requestId", "ref", "bytes"], ["baseTx", "diffLimit"])) return bad("expected requestId, ref and bytes");
      if (!isRid(input.requestId)) return bad("requestId");
      if (typeof input.ref !== "string") return bad("ref");
      if (!isBytes(input.bytes)) return bad("bytes");
      if (!optional("baseTx") && !isDecimal(input.baseTx)) return bad("baseTx");
      if (badLimit()) return bad("diffLimit");
      return tooBig();
    case "changesSince":
      return exactKeys(input, ["tx"]) && isDecimal(input.tx) ? undefined : bad("tx");
    case "describe":
      if (!exactKeys(input, [], ["budget"])) return bad("unexpected field");
      return optional("budget") || (Number.isInteger(input.budget) && (input.budget as number) >= 1 && (input.budget as number) <= LIMITS.maxDescribeBudget) ? undefined : bad("budget");
    case "traceCell":
      return exactKeys(input, ["ref"]) && typeof input.ref === "string" ? undefined : bad("ref");
    case "revertTo":
      if (!exactKeys(input, ["requestId", "tx"], ["baseTx", "diffLimit"])) return bad("expected requestId and tx");
      if (badLimit()) return bad("diffLimit");
      if (!Number.isSafeInteger(input.requestId) || (input.requestId as number) < 1) return bad("requestId");
      if (!isDecimal(input.tx)) return bad("tx");
      return optional("baseTx") || isDecimal(input.baseTx) ? undefined : bad("baseTx");
    case "open":
      if (!exactKeys(input, ["format", "bytes"], ["timeZone"])) return bad("expected format and bytes");
      if (input.format !== "xlsx" && input.format !== "csv") return bad("format");
      if (!isBytes(input.bytes)) return bad("bytes");
      if (!optional("timeZone") && typeof input.timeZone !== "string") return bad("timeZone");
      return tooBig();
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
      if (!exactKeys(input, ["requestId", "edits"], ["baseTx", "diffLimit"])) return bad("expected requestId and edits");
      if (!optional("baseTx") && !isDecimal(input.baseTx)) return bad("baseTx");
      if (badLimit()) return bad("diffLimit");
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
    case "setTimeZone":
      return exactKeys(e, ["op", "timeZone"]) && isStr(e.timeZone);
  }
  return false;
}

type Entry = Record<string, unknown>;

/** The entry with its keys in a fixed order (receipts compare the text). */
function normalize(e: Entry): Entry {
  if (!Object.hasOwn(e, "op")) return { ref: e.ref, input: e.input };
  const order = ["op", "ref", "input", "format", "sheet", "name", "index", "id", "scope", "definition", "timeZone"];
  const out: Entry = {};
  for (const k of order) if (e[k] !== undefined) out[k] = e[k];
  return out;
}

/** The field count of each record of a CSV, scanned as the engine parses it (M12 §6.1 conflicts). */
function csvExtent(bytes: Uint8Array): { rows: number; cols: number; has(r: number, c: number): boolean } {
  const lengths: number[] = [];
  let i = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf ? 3 : 0;
  let fields = 1;
  let quoted = false;
  let open = i < bytes.length;
  for (; i < bytes.length; i++) {
    const b = bytes[i];
    if (quoted) {
      if (b === 0x22) {
        if (bytes[i + 1] === 0x22) i++;
        else quoted = false;
      }
    } else if (b === 0x22) {
      quoted = true;
    } else if (b === 0x2c) {
      fields++;
    } else if (b === 0x0a || b === 0x0d) {
      if (b === 0x0d && bytes[i + 1] === 0x0a) i++;
      lengths.push(fields);
      fields = 1;
      open = i + 1 < bytes.length;
    }
  }
  if (open) lengths.push(fields);
  const cols = lengths.reduce((m, n) => Math.max(m, n), 0);
  return { rows: lengths.length, cols, has: (r, c) => r < lengths.length && c < lengths[r] };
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
    if (method === "fork") {
      // M12 §2: the target object runs the fork; it asks the source for its state.
      const { target, ...rest } = input as Input;
      const defect = checkContext(target);
      if (defect) return fail("InvalidContext", defect.message, { ...defect.details, field: "target" });
      const t = target as Context;
      if (t.role === "viewer") return fail("RoleForbidden");
      if (t.workbook === c.workbook) return fail("InvalidRequest", "invalid input: the target is the source");
      const stub = env.WORKBOOKS.get(env.WORKBOOKS.idFromName(t.workbook));
      return await stub.fork(t, { ...rest, source: c }) as Outcome;
    }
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
  fork(ctx: C.SheetContext, input: C.ForkInput): Reply<C.ForkValue> { return dispatch(this.env, "fork", ctx, input) as Reply<C.ForkValue>; }
  importCsv(ctx: C.SheetContext, input: C.ImportCsvInput): Reply<C.ImportCsvValue> { return dispatch(this.env, "importCsv", ctx, input) as Reply<C.ImportCsvValue>; }
  stats(ctx: C.SheetContext, input: C.StatsInput): Reply<C.StatsValue> { return dispatch(this.env, "stats", ctx, input) as Reply<C.StatsValue>; }
  digest(ctx: C.SheetContext, input: C.DigestInput): Reply<C.DigestValue> { return dispatch(this.env, "digest", ctx, input) as Reply<C.DigestValue>; }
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
  /** Whether every digest table of this store has its digest_version column. */
  private digestVersions = false;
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
    return this.guarded(() => this.serve(method, ctx, input));
  }

  /** One step served alone: a refusal or failure becomes its Outcome. */
  private guarded(step: () => Promise<Outcome>): Promise<Outcome> {
    return this.ctx.blockConcurrencyWhile(async () => {
      try {
        return await step();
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

  /**
   * M12 §2: a fork onto this object (the target). The target settles
   * alone, then asks the source for its state outside its own lock, then
   * settles again and loads; so forks crossing between two objects never
   * wait on each other, a target that exists refuses before it calls its
   * source, and of concurrent identical forks the first to load wins.
   */
  async fork(ctx: Context, input: Input): Promise<Outcome> {
    const source = input.source as Context;
    const key = await sha256(utf8.encode(JSON.stringify([source.workbook, source.organization, source.canvas,
      input.requestId, input.at ?? null, ctx.workbook, ctx.organization, ctx.canvas])));
    const settled = await this.guarded(async () => (await this.forkTarget(ctx, key)) ?? { ok: true, value: null });
    if (!settled.ok || settled.value !== null) return settled;
    let image: Outcome;
    try {
      const stub = this.env.WORKBOOKS.get(this.env.WORKBOOKS.idFromName(source.workbook));
      image = await stub.call("forkSource" as Method, source, input.at === undefined ? {} : { at: input.at }) as Outcome;
    } catch (error) {
      return unavailable("the source object is unavailable: " + String((error as Error)?.message ?? error).slice(0, 200));
    }
    if (!image.ok) return image;
    const { image: bytes, sourceTx } = image.value as { image: Uint8Array; sourceTx: string };
    return this.guarded(async () => (await this.forkTarget(ctx, key)) ?? this.load(ctx, "fork", bytes, key, undefined, sourceTx));
  }

  /** The fork's answer when this target is already settled (made, taken or destroyed). */
  private async forkTarget(ctx: Context, key: string): Promise<Outcome | undefined> {
    await this.wake(ctx.workbook);
    const stone = this.tombstone();
    if (stone) {
      return stone.organization !== ctx.organization || stone.canvas !== ctx.canvas
        ? fail("TenantMismatch", "the workbook belongs to another tenant") : fail("Deleted");
    }
    const meta = this.meta();
    if (!meta) return undefined;
    if (meta.organization !== ctx.organization || meta.canvas !== ctx.canvas) {
      return fail("TenantMismatch", "the workbook belongs to another tenant");
    }
    return meta.format === "fork" && meta.digest === key ? { ok: true, value: JSON.parse(meta.value) } : fail("WorkbookExists");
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
      const tz = input.timeZone as string | undefined;
      const digest = await sha256(bytes) + (tz === undefined ? "" : ":" + tz);
      if (meta) {
        await this.ensureOpen();
        if (meta.format === format && meta.digest === digest) return { ok: true, value: JSON.parse(meta.value) };
        return fail("WorkbookExists");
      }
      return this.load(ctx, format, bytes, digest, tz);
    }
    if (!meta) return fail("WorkbookNotFound");
    // head, stats and digest answer from storage (M12 §3, §4).
    if (method === "head" || method === "stats" || method === "digest") {
      if (this.mismatch) return this.mismatch;
      const id = this.sql.exec<{ engine: string; tx: number; value_digest: string }>("SELECT engine, tx, value_digest FROM identity").one();
      const tx = String(id.tx - 1);
      if (method === "head") return this.sized({ tx, digest: id.value_digest, engine: id.engine });
      if (method === "stats") {
        const counts = this.storedCounts() ?? this.facts(await this.ensureOpen());
        const clock = this.sql.exec<{ clock_ms: string }>("SELECT clock_ms FROM journal WHERE seq = ?", id.tx).one().clock_ms;
        return this.sized({ tx, cells: counts.cells, formulaCells: counts.formulaCells, sheets: counts.sheets,
          bytes: this.ctx.storage.sql.databaseSize, lastWriteMs: clock });
      }
      const at = Number(input.at);
      if (at > id.tx - 1) return fail("InvalidRequest", "at is past the head");
      let digest = at === id.tx - 1 ? id.value_digest : this.hasTable("digests")
        ? this.sql.exec<{ value_digest: string }>("SELECT value_digest FROM digests WHERE seq = ?", at + 1).toArray()[0]?.value_digest
        : undefined;
      if (digest === undefined) {
        // A transaction committed before M12 recorded digests, so before the version 2 digest: replayed.
        const session = await this.ensureOpen();
        const past = this.pastHandle(at);
        try {
          digest = this.digestOf(session, 1, past);
        } finally {
          session.engine.close(past);
        }
      }
      return this.sized({ tx, at: input.at, digest });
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
      case "importCsv":
        return this.importCsv(session, ctx, input);
      case "forkSource" as Method: {
        const at = input.at === undefined ? this.head - 1 : Number(input.at);
        if (at > this.head - 1) return fail("InvalidRequest", "at is past the head");
        const handle = at < this.head - 1 ? this.pastHandle(at) : session.handle;
        try {
          const image = session.engine.call({ op: "checkpoint", handle, clock_ms: "0", seed: "0" }) as string;
          return { ok: true, value: { image: utf8.encode(image), sourceTx: String(at) } };
        } finally {
          if (handle !== session.handle) session.engine.close(handle);
        }
      }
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
        const value: Record<string, unknown> = { tx, sheets: payload.sheets, names: payload.names };
        if (input.settings === true) value.settings = { timeZone: this.facts(session).timeZone };
        return this.sized(value);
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
    const restored = this.fromSnapshot(base, file, tx + 1, false);
    const engine = restored.session?.engine ?? liveEngine();
    const handle = restored.session?.handle ?? engine.start(this, { op: "restore", base, deltas: [] }, file).handle;
    try {
      this.replayRows(engine, handle, restored.from, tx + 1, false);
    } catch (error) {
      engine.close(handle);
      throw error;
    }
    return handle;
  }

  /** Replays journal rows `after < seq <= upto` onto `handle`; an importCsv row carries its file. */
  private replayRows(engine: Engine, handle: string, after: number, upto: number, lazy: boolean) {
    const prefix = '{"op":"replay","handle":' + JSON.stringify(handle) + (lazy ? ',"lazy":true' : "") + ',"delta":';
    const files = new Set(this.hasTable("journal_files")
      ? this.sql.exec<{ seq: number }>("SELECT DISTINCT seq FROM journal_files WHERE seq > ? AND seq <= ?", after, upto).toArray().map((r) => r.seq)
      : []);
    for (const row of this.sql.exec<{ seq: number; delta: string }>("SELECT seq, delta FROM journal WHERE seq > ? AND seq <= ? ORDER BY seq", after, upto)) {
      if (!files.has(row.seq)) {
        engine.callText(prefix + row.delta + "}");
        continue;
      }
      const file = join(this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM journal_files WHERE seq = ? ORDER BY part", row.seq).toArray().map((p) => p.bytes));
      engine.call({ op: "replay", handle, lazy, delta: JSON.parse(row.delta) }, file);
    }
  }

  private storedCounts(): Counts | undefined {
    if (!this.hasTable("counts")) return undefined;
    return this.sql.exec<Counts>("SELECT cells, formulas AS formulaCells, sheets FROM counts").toArray()[0];
  }

  private facts(session: Session): Counts & { timeZone: string } {
    return session.engine.call({ op: "facts", handle: session.handle });
  }

  private writeCounts(counts: Counts) {
    this.sql.exec("DELETE FROM counts");
    this.sql.exec("INSERT INTO counts(cells, formulas, sheets) VALUES (?, ?, ?)", counts.cells, counts.formulaCells, counts.sheets);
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
  private conflict(session: Session, base: number, entries: Entry[],
    csv?: { ref: string; extent: ReturnType<typeof csvExtent> }): Failure | undefined {
    if (base >= this.head - 1) return undefined;
    const after = base + 1;
    const structuralWrite = entries.some((e) => e.op !== undefined && e.op !== "setFormat");
    const structural = this.hasTable("structs")
      && this.sql.exec("SELECT 1 FROM structs WHERE seq > ? LIMIT 1", after).toArray().length > 0;
    const found = new Map<string, [number, number, number]>();
    const targets: Entry[] = csv ? [{ ref: csv.ref }] : structuralWrite ? [] : entries;
    for (const e of targets) {
      let r: { sheet_id: number; top: number; left: number; bottom: number; right: number };
      try {
        r = session.engine.call({ op: "resolve", handle: session.handle, ref: e.ref });
      } catch (error) {
        if (error instanceof Refusal) continue;
        throw error;
      }
      const bottom = csv ? r.top + csv.extent.rows - 1 : r.bottom;
      const right = csv ? r.left + csv.extent.cols - 1 : r.right;
      for (const c of this.sql.exec<{ sheet_id: number; row: number; col: number }>(
        "SELECT sheet_id, row, col FROM cells WHERE sheet_id = ? AND row BETWEEN ? AND ? AND col BETWEEN ? AND ? AND seq > ?",
        r.sheet_id, r.top, bottom, r.left, right, after)) {
        if (csv && !csv.extent.has(c.row - r.top, c.col - r.left)) continue;
        found.set(c.sheet_id + ":" + c.row + ":" + c.col, [c.sheet_id, c.row, c.col]);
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
    const keyed: Record<string, unknown> = { revertTo: input.tx, baseTx: input.baseTx ?? null };
    if (input.diffLimit !== undefined) keyed.diffLimit = input.diffLimit;
    const editsText = JSON.stringify(keyed);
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
    return this.commit(session, ctx, rid, editsText, { op: "apply2", entries, unbounded: true }, input.diffLimit as number | undefined);
  }

  /** M12 §6.1: a CSV written from its anchor as one transaction, in apply's key space. */
  private async importCsv(session: Session, ctx: Context, input: Input): Promise<Outcome> {
    const rid = input.requestId as number;
    const bytes = input.bytes as Uint8Array;
    const editsText = JSON.stringify({ importCsv: input.ref, sha256: await sha256(bytes), baseTx: input.baseTx ?? null,
      diffLimit: input.diffLimit ?? null });
    const stored = this.receipt(rid);
    if (stored) {
      if (stored.edits !== editsText) return fail("RequestMismatch");
      return { ok: true, value: JSON.parse(stored.result) };
    }
    if (input.baseTx !== undefined) {
      const base = Number(input.baseTx);
      if (base > this.head - 1) return fail("InvalidRequest", "baseTx is past the head");
      const refused = this.conflict(session, base, [], { ref: input.ref as string, extent: csvExtent(bytes) });
      if (refused) return refused;
    }
    return this.commit(session, ctx, rid, editsText, { op: "import", ref: input.ref }, (input.diffLimit as number | undefined) ?? LIMITS.maxChangeCells, bytes);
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

  private async load(ctx: Context, format: string, bytes: Uint8Array, digest: string, tz?: string,
    sourceTx?: string): Promise<Outcome> {
    const host = this.host();
    const clock = host.load?.clock_ms ?? String(Date.now());
    const entropy = host.load?.seed ?? seed();
    const engine = liveEngine();
    const op = format === "empty" ? "create" : format === "fork" ? "fork" : "open";
    const request: Record<string, unknown> = { op, clock_ms: clock, seed: entropy };
    if (format === "csv") request.format = "csv";
    if (format === "xlsx") request.maxExpanded = LIMITS.maxImportExpandedBytes;
    if (tz !== undefined) request.tz = tz;
    const started = engine.start(this, request, format === "empty" ? undefined : bytes);
    const session = { engine, handle: started.handle };
    const counts = this.facts(session);
    const over = overLimit(undefined, counts);
    if (over) {
      engine.close(started.handle);
      return over;
    }
    this.drop();
    this.session = session;
    this.trace("LoadApply", 0, 1);
    const value = sourceTx === undefined ? { tx: "0", engine: RELEASE } : { tx: "0", engine: RELEASE, sourceTx };
    try {
      await this.commitLoad(ctx, session, format, bytes, digest, clock, started.base, JSON.stringify(value), counts);
    } catch (error) {
      this.drop();
      throw error;
    }
    this.head = 1;
    this.snapshotTx = 0;
    this.trace("LoadAppend", 0, 1);
    return { ok: true, value };
  }

  private async commitLoad(ctx: Context, session: Session, format: string, bytes: Uint8Array, digest: string,
    clock: string, base: unknown, value: string, counts: Counts) {
    const { engine } = session;
    const cells: [number, number, number][] = engine.call({ op: "cells", handle: session.handle });
    const valueDigest = this.digestOf(session);
    const actor = JSON.stringify(ctx.actor);
    this.ctx.storage.transactionSync(() => {
      this.createTables();
      this.sql.exec("INSERT INTO meta(organization, canvas, workbook, format, digest, value) VALUES (?, ?, ?, ?, ?, ?)",
        ctx.organization, ctx.canvas, ctx.workbook, format, digest, value);
      this.sql.exec("INSERT INTO journal(seq, delta, actor, clock_ms) VALUES (1, ?, ?, ?)", JSON.stringify(base), actor, clock);
      if (format !== "empty") chunks(bytes).forEach((part, i) => this.sql.exec("INSERT INTO base_parts(part, bytes) VALUES (?, ?)", i, part));
      for (const [s, r, c] of cells) this.sql.exec("INSERT INTO cells(sheet_id, row, col, seq) VALUES (?, ?, ?, 1)", s, r, c);
      this.writeIdentity(1, valueDigest);
      this.writeCounts(counts);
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
      "CREATE TABLE IF NOT EXISTS identity(engine TEXT NOT NULL, tx INTEGER NOT NULL, value_digest TEXT NOT NULL, digest_version INTEGER NOT NULL DEFAULT 1)",
      "CREATE TABLE IF NOT EXISTS snapshots(tx INTEGER PRIMARY KEY, parts INTEGER NOT NULL, value_digest TEXT NOT NULL, engine TEXT NOT NULL, digest_version INTEGER NOT NULL DEFAULT 1)",
      "CREATE TABLE IF NOT EXISTS snapshot_parts(tx INTEGER NOT NULL, part INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY (tx, part))",
      "CREATE TABLE IF NOT EXISTS changes(seq INTEGER NOT NULL, part INTEGER NOT NULL, cells INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY (seq, part))",
      "CREATE TABLE IF NOT EXISTS structs(seq INTEGER PRIMARY KEY)",
      "CREATE TABLE IF NOT EXISTS counts(cells INTEGER NOT NULL, formulas INTEGER NOT NULL, sheets INTEGER NOT NULL)",
      "CREATE TABLE IF NOT EXISTS digests(seq INTEGER PRIMARY KEY, value_digest TEXT NOT NULL, digest_version INTEGER NOT NULL DEFAULT 1)",
      "CREATE TABLE IF NOT EXISTS journal_files(seq INTEGER NOT NULL, part INTEGER NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY (seq, part))",
      "CREATE TABLE IF NOT EXISTS migrations(seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, at_tx INTEGER NOT NULL, before_digest TEXT NOT NULL, after_digest TEXT NOT NULL, engine TEXT NOT NULL)",
    ]) this.sql.exec(statement);
  }

  /** Records a digest of this release's version (DIGEST_VERSION) as the head's. */
  private writeIdentity(tx: number, valueDigest: string) {
    this.sql.exec("CREATE TABLE IF NOT EXISTS digests(seq INTEGER PRIMARY KEY, value_digest TEXT NOT NULL, digest_version INTEGER NOT NULL DEFAULT 1)");
    this.addDigestVersions();
    this.sql.exec("INSERT INTO digests(seq, value_digest, digest_version) VALUES (?, ?, ?) ON CONFLICT(seq) DO UPDATE SET value_digest = excluded.value_digest, digest_version = excluded.digest_version",
      tx, valueDigest, DIGEST_VERSION);
    this.sql.exec("DELETE FROM identity");
    this.sql.exec("INSERT INTO identity(engine, tx, value_digest, digest_version) VALUES (?, ?, ?, ?)", RELEASE, tx, valueDigest, DIGEST_VERSION);
  }

  /**
   * Gives a store written before the version 2 digest a digest_version column
   * beside each recorded digest. Its rows are version 1, and so is every row
   * an earlier release writes after a rollback (the column's default).
   */
  private addDigestVersions() {
    if (this.digestVersions) return;
    for (const table of ["identity", "snapshots", "digests"]) {
      const has = this.sql.exec("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? AND sql LIKE '%digest_version%'", table).toArray();
      if (this.hasTable(table) && has.length === 0) {
        this.sql.exec(`ALTER TABLE ${table} ADD COLUMN digest_version INTEGER NOT NULL DEFAULT 1`);
      }
    }
    this.digestVersions = true;
  }

  /** The value digest of an open session, in `version` (absent: this release's). */
  private digestOf(session: Session, version: number = DIGEST_VERSION, handle: string = session.handle): string {
    return session.engine.call({ op: "digest", handle, version }) as string;
  }

  /**
   * The open session, or a cold open: the newest snapshot of this release
   * that reproduces its digest plus the journal rows after it, else the base
   * plus every row. Rows stream from SQLite one at a time and go to the
   * engine as their stored text, which checks each row's tx and base.
   *
   * M12 §10: first lazily, with the values the snapshot carries and the rows
   * applied without evaluating, then one evaluation; only when that does not
   * reproduce the recorded digest does the strict replay below decide.
   */
  private async ensureOpen(): Promise<Session> {
    if (this.mismatch) throw new Refusal(this.mismatch);
    if (this.session && this.session.engine.owns(this, this.session.handle)) return this.session;
    this.session = undefined;
    return (await this.openSession(true)) ?? (await this.openSession(false))!;
  }

  private async openSession(lazy: boolean): Promise<Session | undefined> {
    const count = this.sql.exec<{ n: number; first: number | null; last: number | null }>(
      "SELECT count(*) AS n, min(seq) AS first, max(seq) AS last FROM journal").one();
    const head = count.n;
    if (head < 1 || count.first !== 1 || count.last !== head) throw new Error("the journal is not contiguous from 1");
    const base = JSON.parse(this.sql.exec<{ delta: string }>("SELECT delta FROM journal WHERE seq = 1").one().delta);
    const file = base.kind === "empty" ? undefined
      : join(this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM base_parts ORDER BY part").toArray().map((p) => p.bytes));
    // DAV-25 decision B: the head's digest is checked in the version it was recorded in
    const identity = this.sql.exec<{ value_digest: string; digest_version?: number }>("SELECT * FROM identity").toArray()[0];
    const recorded = identity?.value_digest;
    const version = identity?.digest_version ?? 1;
    let { session, from } = this.fromSnapshot(base, file, head, lazy);
    if (!session) {
      const engine = liveEngine();
      session = { engine, handle: engine.start(this, { op: "restore", base, deltas: [] }, file).handle };
    }
    try {
      this.replayRows(session.engine, session.handle, from, head, lazy);
      const value = this.digestOf(session, version);
      if (lazy && value !== recorded) {
        session.engine.close(session.handle);
        return undefined;
      }
      if (recorded !== undefined && value !== recorded) {
        if (!this.host().migrate?.includes("engine")) {
          this.mismatch = fail("EngineMismatch", "this engine cannot reproduce the recorded value digest", { retryable: true });
          throw new Refusal(this.mismatch);
        }
        const migrated = this.digestOf(session);
        this.ctx.storage.transactionSync(() => {
          this.sql.exec("INSERT INTO migrations(kind, at_tx, before_digest, after_digest, engine) VALUES ('engine', ?, ?, ?, ?)",
            head, recorded, migrated, RELEASE);
          this.sql.exec("DELETE FROM snapshot_parts");
          this.sql.exec("DELETE FROM snapshots");
          this.writeIdentity(head, migrated);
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

  /**
   * The newest snapshot of this release at or before journal row `last`,
   * restored (`lazy`: with the values it carries), or no session.
   */
  private fromSnapshot(base: unknown, file: Uint8Array | undefined, last: number, lazy: boolean): { session?: Session; from: number } {
    const [snapshot] = this.sql.exec<{ tx: number; parts: number; value_digest: string; digest_version?: number }>(
      "SELECT * FROM snapshots WHERE engine = ? ORDER BY tx DESC LIMIT 1", RELEASE).toArray();
    if (!snapshot || snapshot.tx < 1 || snapshot.tx > last) return { from: 1 };
    const parts = this.sql.exec<{ bytes: ArrayBuffer }>("SELECT bytes FROM snapshot_parts WHERE tx = ? ORDER BY part", snapshot.tx).toArray();
    if (parts.length !== snapshot.parts) return { from: 1 };
    const engine = liveEngine();
    let handle: string | undefined;
    try {
      const checkpoint = decoder.decode(join(parts.map((p) => p.bytes)));
      handle = engine.start(this, { op: "restore", base, deltas: [], checkpoint, lazy }, file).handle;
      const restored = { engine, handle };
      if (this.digestOf(restored, snapshot.digest_version ?? 1) === snapshot.value_digest) return { session: restored, from: snapshot.tx };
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
    const keyed: Record<string, unknown> = { edits: entries, baseTx: input.baseTx ?? null };
    if (input.diffLimit !== undefined) keyed.diffLimit = input.diffLimit;
    const editsText = cellOnly && input.baseTx === undefined && input.diffLimit === undefined ? JSON.stringify(entries)
      : JSON.stringify(keyed);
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
    return this.commit(session, ctx, rid, editsText, { op: "apply2", entries, unbounded: false }, input.diffLimit as number | undefined);
  }

  /**
   * One write (apply2 or import) committed. Without `diffLimit` its value is
   * M11's (§4 size rule). With it (M12 §5), the value as M11 would answer
   * carries `counts` and is cut to the limit; either way the change set
   * stored for changesSince is the one without the limit.
   */
  private async commit(session: Session, ctx: Context, rid: number, editsText: string, write: Record<string, unknown>,
    diffLimit: number | undefined, file?: Uint8Array): Promise<Outcome> {
    const host = this.host();
    const clock = host.edit?.clock_ms ?? String(Date.now());
    const entropy = host.edit?.seed ?? seed();
    const before = this.storedCounts() ?? this.facts(session);
    const request = { ...write, handle: session.handle, clock_ms: clock, seed: entropy, ...(diffLimit === undefined ? {} : { diffLimit }) };
    const raw = session.engine.raw(request, file);
    const text = decoder.decode(raw);
    const response = JSON.parse(text);
    if (!response || !("ok" in response)) return engineFailure(String(response?.error));
    const p = response.ok;
    if (p.poisoned) this.drop();
    if (p.refused) return refusedFailure(p);
    // The engine has applied the edits: until the commit is durable, any failure discards the session.
    try {
      const over = overLimit(before, p.after);
      if (over) {
        this.drop();
        return over;
      }
      const seq = this.head + 1;
      const tx = String(seq - 1);
      if (p.delta.tx_id !== tx) throw new Error("the engine's head is not the journal's");
      const cut = (changes: Record<string, unknown>) => ({ ...changes, cells: null, truncated: true });
      // M11 §4 on the value as it is without diffLimit (its diff counted, not built, when cut).
      const size = (changes: unknown, previous: unknown) =>
        utf8Length(JSON.stringify({ tx, diff: null, previous, changes })) - 4 + (p.diffBytes as number);
      let { changes, previous } = p;
      if (size(changes, previous) > LIMITS.maxResultBytes && changes.cells !== null) changes = cut(changes);
      if (size(changes, previous) > LIMITS.maxResultBytes) previous = null;
      let value: Record<string, unknown> = { tx, diff: p.diff, previous, changes };
      if (diffLimit === undefined) {
        if (size(changes, previous) > LIMITS.maxResultBytes) {
          this.drop();
          return fail("ResultTooLarge");
        }
      } else {
        const shown = changes.cells !== null && p.counts.cells > diffLimit ? cut(changes) : changes;
        value = { tx, diff: p.diff, previous, changes: shown, counts: p.counts };
        if (shown.truncated || p.diff === null) value.truncated = true;
      }
      const result = JSON.stringify(value);
      if (utf8Length(result) > LIMITS.maxResultBytes) {
        this.drop();
        return fail("ResultTooLarge");
      }
      this.trace("Apply", rid, seq);
      const delta = JSON.stringify(p.delta);
      const changesText = JSON.stringify(changes);
      const touched = p.touched as [number, number, number][];
      const structure = changes.structure as { op: string; sheet_id: number; at?: number; count?: number }[];
      const valueDigest = this.digestOf(session);
      const snapshot = seq - this.snapshotTx >= LIMITS.snapshotEvery
        ? utf8.encode(session.engine.call({ op: "checkpoint", handle: session.handle, clock_ms: clock, seed: entropy }) as string)
        : undefined;
      const actor = JSON.stringify(ctx.actor);
      this.ctx.storage.transactionSync(() => {
        this.createTables();
        this.sql.exec("INSERT INTO journal(seq, delta, actor, clock_ms) VALUES (?, ?, ?, ?)", seq, delta, actor, clock);
        if (file) chunks(file).forEach((part, i) => this.sql.exec("INSERT INTO journal_files(seq, part, bytes) VALUES (?, ?, ?)", seq, i, part));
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
        const changedCells = changes.cells === null ? -1 : changes.cells.length;
        chunks(utf8.encode(changesText)).forEach((part, i) =>
          this.sql.exec("INSERT INTO changes(seq, part, cells, data) VALUES (?, ?, ?, ?)", seq, i, changedCells, part));
        if (p.structural) this.sql.exec("INSERT INTO structs(seq) VALUES (?)", seq);
        this.writeIdentity(seq, valueDigest);
        this.writeCounts(p.after);
        if (snapshot) {
          const parts = chunks(snapshot);
          this.sql.exec("DELETE FROM snapshot_parts");
          this.sql.exec("DELETE FROM snapshots");
          this.sql.exec("INSERT INTO snapshots(tx, parts, value_digest, engine, digest_version) VALUES (?, ?, ?, ?, ?)",
            seq, parts.length, valueDigest, RELEASE, DIGEST_VERSION);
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
