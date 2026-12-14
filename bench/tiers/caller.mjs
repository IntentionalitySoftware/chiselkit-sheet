// bench-tiers staging caller: the only Worker with a URL (workers.dev, key-gated).
// It reaches each tier's Sheets entrypoint over a Service Binding and times every
// RPC with Date.now(), which advances across the awaited I/O.
const TIERS = ["T0", "T1", "T2", "T3", "T4"];

function unb64(text) {
  const raw = atob(text);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

function ctxFor(workbook, role = "editor") {
  return {
    version: 1, issuedAt: Date.now(), organization: "org_bench", canvas: "canvas_bench", workbook,
    actor: { kind: "agent", id: "bench", label: "bench" }, role,
  };
}

function decode(value) {
  if (value instanceof ArrayBuffer || ArrayBuffer.isView(value)) return value;
  if (Array.isArray(value)) return value.map(decode);
  if (value && typeof value === "object") {
    const keys = Object.keys(value);
    if (keys.length === 1 && keys[0] === "$bytes") return unb64(value.$bytes);
    return Object.fromEntries(keys.map((k) => [k, decode(value[k])]));
  }
  return value;
}

function summary(outcome) {
  if (!outcome || typeof outcome !== "object") return { ok: false, code: "NoOutcome" };
  if (!outcome.ok) return { ok: false, code: outcome.code, message: outcome.message };
  const v = outcome.value ?? {};
  const out = { ok: true, tx: v.tx };
  if (v.values) out.first = v.values[0]?.[0];
  if (v.diff) out.recomputed = v.diff.recomputed_dependents.length;
  if (v.bytes) out.bytes = v.bytes.length;
  return out;
}

async function one(env, c) {
  const target = env[c.tier];
  if (!target) return { error: "no tier " + c.tier };
  const start = Date.now();
  try {
    if (c.method === "bench") {
      const r = await target.bench(c.workbook, c.op, decode(c.arg));
      const ms = Date.now() - start;
      return { ms, bench: c.op === "dump" ? undefined : r, dump: c.op === "dump" ? r : undefined };
    }
    const outcome = await target[c.method](ctxFor(c.workbook, c.role), decode(c.input ?? {}));
    return { ms: Date.now() - start, ...summary(outcome) };
  } catch (error) {
    return { ms: Date.now() - start, rejected: String(error?.message ?? error).slice(0, 300) };
  }
}

export default {
  async fetch(request, env) {
    if (request.headers.get("x-bench-key") !== env.BENCH_KEY) return new Response("no", { status: 404 });
    if (request.method !== "POST") return new Response("caller", { status: 405 });
    const command = await request.json();
    const t0 = Date.now();
    const results = [];
    if (command.parallel) {
      results.push(...await Promise.all(command.calls.map((c) => one(env, c))));
    } else {
      for (const c of command.calls) {
        // A dump result feeds the next call's load: {"arg":{"$prev":"dump"}}.
        if (c.arg && c.arg.$prev === "dump") c.arg = results[results.length - 1].dump?.result;
        results.push(await one(env, c));
      }
    }
    for (const r of results) if (r.dump && !command.keepDump) r.dump = { tables: Object.keys(r.dump.result ?? {}) };
    return Response.json({ total: Date.now() - t0, results });
  },
};
