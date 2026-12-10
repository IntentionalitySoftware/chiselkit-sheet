// usage: node probe.mjs <wasm> <chainLen> <nest>
import fs from 'fs';
const [file, nStr, kStr] = process.argv.slice(2);
const N = +nStr, K = +kStr;
const { instance } = await WebAssembly.instantiate(fs.readFileSync(file), {});
const e = instance.exports;
const enc = new TextEncoder(), dec = new TextDecoder();
const set = (r, c, s) => { const b = enc.encode(s); const p = e.alloc(b.length); new Uint8Array(e.memory.buffer, p, b.length).set(b); return e.wb_set(r, c, p, b.length); };
const get = (r, c) => { const n = e.wb_get(r, c); return dec.decode(new Uint8Array(e.memory.buffer, e.out_ptr(), n)); };
e.wb_new();
set(N + 1, 1, '1');
for (let i = N; i >= 1; i--) {
  let f = `A${i + 1}`;
  for (let k = 0; k < K; k++) f = (k % 3 == 0 ? `SUM(${f})` : k % 3 == 1 ? `MAX(${f},0)` : `ROUND(${f},0)`);
  set(i, 1, `=${f}+1`);
}
e.wb_eval();
const vals = [];
for (let i = 1; i <= N; i++) vals.push(get(i, 1));
const errs = vals.map((v, i) => [i + 1, v]).filter(([, v]) => !v.startsWith('Number'));
console.log(JSON.stringify({ N, K, A1: vals[0], errors: errs.length, firstErrors: errs.slice(0, 3) }));
