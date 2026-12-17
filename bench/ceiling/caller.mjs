// Measurement caller (CHIS-176). The only service with a socket; it reaches the measurement build's
// Sheets entrypoint over a Service Binding, the way CanvasView's gateway does, generates synthetic
// workbooks itself (so nothing large crosses the internet), and times every RPC at the caller.
// Every request needs the x-ceiling-key header to equal env.KEY. Replies carry sizes, codes and times,
// never cell contents.
import { generate } from "./shapes.mjs";

const ACTOR = { kind: "system", id: "ceiling", label: "ceiling" };
const ctxFor = (wb) => ({ version: 1, issuedAt: Date.now(), organization: "org_ceiling", canvas: "cv_ceiling", workbook: wb, actor: ACTOR, role: "manager" });

function summarize(method, outcome) {
  if (!outcome || typeof outcome !== "object") return { ok: false, code: "NoOutcome" };
  if (!outcome.ok) return { ok: false, code: outcome.code, message: String(outcome.message).slice(0, 300), details: outcome.details };
  const v = outcome.value ?? {};
  const s = { ok: true };
  if (v.tx !== undefined) s.tx = v.tx;
  if (method === "read") { s.rows = v.rows; s.cols = v.cols; if (globalThis.CEILING_VALUES) { s.values = v.values; s.spills = v.spills; } }
  if (method === "apply" || method === "importCsv" || method === "revertTo") {
    s.counts = v.counts; s.truncated = v.truncated ?? false;
    s.changeCells = v.changes?.cells === null ? null : v.changes?.cells?.length;
    s.diffNull = v.diff === null; s.previousNull = v.previous === null;
  }
  if (method === "changesSince") { s.txs = v.changes?.length; s.cells = (v.changes ?? []).reduce((n, c) => n + (c.cells ? c.cells.length : 0), 0); }
  if (method === "export") s.bytes = v.bytes?.length;
  if (method === "stats") s.stats = v;
  return s;
}

async function timed(env, method, wb, input) {
  const started = Date.now();
  let outcome, rejected;
  try { outcome = await env.SHEETS[method](ctxFor(wb), input); } catch (error) { rejected = String(error?.message ?? error).slice(0, 300); }
  const ms = Date.now() - started;
  let jsonBytes = null;
  if (outcome?.ok) { try { jsonBytes = method === "export" ? outcome.value.bytes.length : JSON.stringify(outcome.value).length; } catch { jsonBytes = -1; } }
  return rejected !== undefined ? { method, ms, ok: false, code: "Rejected", message: rejected } : { method, ms, jsonBytes, ...summarize(method, outcome) };
}

export default {
  async fetch(request, env) {
    if (request.headers.get("x-ceiling-key") !== env.KEY) return new Response("no", { status: 404 });
    const cmd = await request.json();
    const enc = new TextEncoder();
    switch (cmd.op) {
      case "gen": {
        // {wb, shape, size, method: "open"|"importCsv", ref?, part?, parts?}
        const g0 = Date.now();
        const { csv, facts } = generate(cmd.shape, cmd.size, cmd.part ?? 0, cmd.parts ?? 1);
        const bytes = enc.encode(csv);
        const genMs = Date.now() - g0;
        const input = cmd.method === "importCsv" ? { requestId: cmd.requestId, ref: cmd.ref ?? "A1", bytes, diffLimit: 0 } : { format: "csv", bytes };
        const r = await timed(env, cmd.method ?? "open", cmd.wb, input);
        return Response.json({ ...r, genMs, csvBytes: bytes.length, facts });
      }
      case "seq": {
        globalThis.CEILING_VALUES = cmd.values === true; // synthetic workbooks only
        // {wb, calls: [{method, input}]}: run in order, stop at the first failure unless keepGoing
        const out = [];
        for (const c of cmd.calls) {
          const input = JSON.parse(JSON.stringify(c.input ?? {}), (k, v) => (v && typeof v === "object" && "$bytes" in v ? enc.encode(v.$bytes) : v && typeof v === "object" && "$b64" in v ? Uint8Array.from(atob(v.$b64), (ch) => ch.charCodeAt(0)) : v));
          const r = await timed(env, c.method, cmd.wb, input);
          out.push(r);
          if (!r.ok && !cmd.keepGoing) break;
        }
        return Response.json(out);
      }
      case "diag": {
        const started = Date.now();
        let r;
        try { r = await env.SHEETS.diag(cmd.wb, cmd.what); } catch (error) { r = { error: String(error?.message ?? error).slice(0, 300) }; }
        return Response.json({ ms: Date.now() - started, ...r });
      }
    }
    return new Response("bad op", { status: 400 });
  },
};
