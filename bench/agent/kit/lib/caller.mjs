// Local bridge Worker for the benchmark kit: the only service with a socket. It forwards one RPC to the
// engine's Sheets entrypoint over a Service Binding, the way tests/m10/caller.mjs does.
// POST / {"method": "...", "args": [ctx, input]}; byte fields travel as {"$bytes": base64}.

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
    return Object.fromEntries(keys.map((key) => [key, decode(value[key])]));
  }
  return value;
}

function encode(value) {
  if (value instanceof Uint8Array) return { $bytes: b64(value) };
  if (Array.isArray(value)) return value.map(encode);
  if (value && typeof value === "object") return Object.fromEntries(Object.keys(value).map((k) => [k, encode(value[k])]));
  return value;
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("sheet bridge", { status: 405 });
    const command = await request.json();
    const start = Date.now();
    try {
      const outcome = await env.SHEETS[command.method](...decode(command.args ?? []));
      return Response.json({ settled: "resolved", outcome: encode(outcome), ms: Date.now() - start });
    } catch (error) {
      return Response.json({ settled: "rejected", error: String(error?.stack ?? error).slice(0, 2000), ms: Date.now() - start });
    }
  },
};
