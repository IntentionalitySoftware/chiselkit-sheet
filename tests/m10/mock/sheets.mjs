// M10 harness control (tests/m10/controls.py): NOT a candidate. A deliberately
// tiny engine stand-in that proves the gate's wiring (Service Binding RPC,
// bytes, concurrency, dropped calls, the default fetch, the probe, the trap
// hook, the overload proxy, SIGKILL durability) and that its detectors bite.
// HOST.mode picks a behaviour: "good", "throw" (inspect rejects), "keep"
// (reuses a trapped instance), "rethrow" (stub errors escape as rejections).
import { DurableObject, WorkerEntrypoint } from "cloudflare:workers";
import wasm from "./engine.wasm";

let instance;
function engine(mode) {
  if (!instance || (instance.lost && mode !== "keep")) {
    instance = { exports: new WebAssembly.Instance(wasm, {}).exports, lost: false };
  }
  return instance;
}

export class WorkbookObject extends DurableObject {
  async run(mode, op, payload) {
    const sql = this.ctx.storage.sql;
    if (op === "write") {
      sql.exec("CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)");
      sql.exec("INSERT INTO journal(delta) VALUES (?)", JSON.stringify(payload));
      const [{ n }] = sql.exec("SELECT COUNT(*) AS n FROM journal").toArray();
      return { ok: true, value: { tx: String(n - 1) } };
    }
    if (op === "count") {
      const has = sql.exec("SELECT 1 FROM sqlite_master WHERE name = 'journal'").toArray().length > 0;
      const n = has ? sql.exec("SELECT COUNT(*) AS n FROM journal").one().n : 0;
      return { ok: true, value: { tx: String(n - 1), rows: n } };
    }
    if (op === "engine") {
      const current = engine(mode);
      try {
        return { ok: true, value: { answer: current.exports.answer() } };
      } catch (error) {
        current.lost = true;
        throw error;
      }
    }
    return { ok: true, value: { bytes: new Uint8Array(payload ?? [80, 75, 3, 4]) } };
  }
}

export class Sheets extends WorkerEntrypoint {
  mode() {
    try { return JSON.parse(this.env.HOST ?? "{}").mode ?? "good"; } catch { return "good"; }
  }
  async relay(ctx, op, payload) {
    const mode = this.mode();
    const ns = this.env.WORKBOOKS;
    try {
      return await ns.get(ns.idFromName(ctx.workbook)).run(mode, op, payload);
    } catch (error) {
      if (mode === "rethrow") throw error;
      return { ok: false, code: "EngineUnavailable", message: String(error).slice(0, 200), details: { retryable: true } };
    }
  }
  create(ctx) { return this.relay(ctx, "count"); }
  open(ctx, input) { return { ok: true, value: { tx: "0", length: input.bytes.length } }; }
  inspect(ctx) {
    if (this.mode() === "throw") throw new Error("mock: inspect throws");
    return this.relay(ctx, "engine");
  }
  resolve(ctx) { return this.relay(ctx, "count"); }
  read(ctx) { return this.relay(ctx, "count"); }
  apply(ctx, input) { return this.relay(ctx, "write", input); }
  export(ctx) { return this.relay(ctx, "bytes"); }
  lastEdited(ctx) { return { ok: true, value: { extra: true }, stray: 1 }; }
  secret() { return { ok: true, value: "an undeclared method" }; }
}

export default { fetch() { return new Response("not found", { status: 404 }); } };
