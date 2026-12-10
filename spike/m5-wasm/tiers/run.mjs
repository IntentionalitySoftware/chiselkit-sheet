import fs from 'fs';
const [file, ...formulas] = process.argv.slice(2);
const { instance } = await WebAssembly.instantiate(fs.readFileSync(file), {});
const e = instance.exports;
for (const f of formulas) {
  const b = new TextEncoder().encode(f);
  const p = e.alloc(b.length);
  new Uint8Array(e.memory.buffer, p, b.length).set(b);
  const n = e.eval_a1(p, b.length);
  const out = n < 0 ? 'ERR' : new TextDecoder().decode(new Uint8Array(e.memory.buffer, e.out_ptr(), n));
  console.log(f, '=>', out);
}
