// M10 test caller (docs/contracts/m10.md §14). The only service with a socket.
// It calls the engine's Sheets entrypoint over a Service Binding exactly as
// CanvasView's gateway will, and reports what it saw to the Python driver.
//
// POST / with a JSON command:
//   {"op":"call", "method", "args":[...]}            one RPC on env.SHEETS
//   {"op":"batch", "calls":[{method,args},...]}      concurrent RPCs, one invocation
//   {"op":"drop", "method", "args"}                  start an RPC and return without awaiting it
//                                                    (workerd may cancel it with the request)
//   {"op":"detach", "method", "args"}                start an RPC, keep it alive with waitUntil,
//                                                    and discard its reply (a lost reply)
//   {"op":"fetch", "method", "path"}                 env.SHEETS_FETCH.fetch (default export)
//   {"op":"probe"}                                   the probe service's report
//   {"op":"control", "method", "args"}               env.CONTROL (trap entry only)
// Arguments use {"$bytes": base64} for a Uint8Array, {"$undefined": true}
// for undefined, {"$now": offsetMs} for Date.now() + offset at call time and
// {"$number": "NaN"} for a number JSON cannot carry.
// Each settled call answers {"settled":"resolved","outcome":...,"json":...}
// where json is JSON.stringify(outcome) taken here, or {"settled":"rejected"}.

function b64(bytes) {
  let text = "";
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text);
}

function unb64(text) {
  const raw = atob(text);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

function decode(value) {
  if (Array.isArray(value)) return value.map(decode);
  if (value && typeof value === "object") {
    const keys = Object.keys(value);
    if (keys.length === 1 && keys[0] === "$bytes") return unb64(value.$bytes);
    if (keys.length === 1 && keys[0] === "$undefined") return undefined;
    if (keys.length === 1 && keys[0] === "$now") return Date.now() + value.$now;
    if (keys.length === 1 && keys[0] === "$number") return Number(value.$number);
    return Object.fromEntries(keys.map((key) => [key, decode(value[key])]));
  }
  return value;
}

function encode(value) {
  if (value instanceof Uint8Array) return { $bytes: b64(value) };
  if (value instanceof ArrayBuffer) return { $arraybuffer: b64(new Uint8Array(value)) };
  if (value === undefined) return { $undefined: true };
  if (typeof value === "number" && !Number.isFinite(value)) return { $number: String(value) };
  if (typeof value === "bigint") return { $bigint: String(value) };
  if (Array.isArray(value)) return value.map(encode);
  if (value && typeof value === "object") {
    const proto = Object.getPrototypeOf(value);
    if (proto !== Object.prototype && proto !== null) return { $object: Object.prototype.toString.call(value) };
    return Object.fromEntries(Object.keys(value).map((key) => [key, encode(value[key])]));
  }
  return value;
}

async function settle(target, method, args) {
  const start = Date.now();
  try {
    const outcome = await target[method](...decode(args ?? []));
    return { settled: "resolved", outcome: encode(outcome), json: JSON.stringify(outcome) ?? null, ms: Date.now() - start };
  } catch (error) {
    return { settled: "rejected", error: String(error?.stack ?? error).slice(0, 2000), ms: Date.now() - start };
  }
}

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "POST") return new Response("caller", { status: 405 });
    const command = await request.json();
    switch (command.op) {
      case "call":
        return Response.json(await settle(env.SHEETS, command.method, command.args));
      case "batch":
        return Response.json(await Promise.all(command.calls.map((c) => settle(env.SHEETS, c.method, c.args))));
      case "drop": {
        // The caller gives up: the RPC is started and never awaited.
        const pending = env.SHEETS[command.method](...decode(command.args ?? []));
        pending.then(() => {}, () => {});
        return Response.json({ dropped: true });
      }
      case "detach": {
        const pending = env.SHEETS[command.method](...decode(command.args ?? []));
        ctx.waitUntil(pending.then(() => {}, () => {}));
        return Response.json({ detached: true });
      }
      case "fetch": {
        const init = { method: command.method ?? "GET" };
        if (init.method !== "GET" && init.method !== "HEAD") init.body = command.body ?? "{}";
        const reply = await env.SHEETS_FETCH.fetch(new Request("https://sheets.internal" + command.path, init));
        return Response.json({ status: reply.status, body: (await reply.text()).slice(0, 500) });
      }
      case "probe":
        return new Response(await (await env.PROBE.fetch("https://probe.internal/")).text(),
          { headers: { "content-type": "application/json" } });
      case "control":
        if (!env.CONTROL) return new Response("no control binding", { status: 400 });
        return Response.json(await settle(env.CONTROL, command.method, command.args));
      default:
        return new Response("unknown op", { status: 400 });
    }
  },
};
