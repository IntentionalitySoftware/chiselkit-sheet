// Shared runner: works in Node, Bun and workerd (no host-specific APIs).
export function runSuite(wasmModule, cases) {
  const out = {};
  for (const [name, req] of cases) {
    const { exports: e } = new WebAssembly.Instance(wasmModule, {});
    try {
    const bytes = new TextEncoder().encode(req);
    const p = e.ck_alloc(bytes.length);
    new Uint8Array(e.memory.buffer, p, bytes.length).set(bytes);
    const n = e.ck_run(p, bytes.length);
    const q = e.ck_out_ptr();
    out[name] = new TextDecoder().decode(new Uint8Array(e.memory.buffer, q, n));
    } catch (err) { out[name] = 'HOST_ERROR ' + String(err); }
  }
  return out;
}
