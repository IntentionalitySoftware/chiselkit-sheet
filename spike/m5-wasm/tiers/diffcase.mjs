// usage: node diffcase.mjs <a.wasm> <b.wasm>  -> per-case comparison of every cell
import fs from 'fs';
const enc = new TextEncoder(), dec = new TextDecoder();
async function load(file) {
  const { instance } = await WebAssembly.instantiate(fs.readFileSync(file), {});
  const e = instance.exports;
  return (cells) => {
    e.wb_new();
    for (const [r, s] of cells) { const b = enc.encode(s); const p = e.alloc(b.length); new Uint8Array(e.memory.buffer, p, b.length).set(b); e.wb_set(r, 1, p, b.length); }
    e.wb_eval();
    return cells.map(([r]) => { const n = e.wb_get(r, 1); return dec.decode(new Uint8Array(e.memory.buffer, e.out_ptr(), n)); });
  };
}
const [fa, fb] = process.argv.slice(2);
const A = await load(fa), B = await load(fb);
const cases = [];
for (let k = 20; k <= 400; k += 20) cases.push([`a k=${k}`, [[1, '=' + '-'.repeat(k) + 'A2+A3'], [2, '=A1'], [3, '=IFERROR(A1,"caught")']]]);
for (const n of [20, 40, 54, 64, 100]) {
  const c = [];
  for (let r = 1; r <= n; r++) c.push([r, `=ABS(IFERROR(A${r + 1},0))`]);
  c.push([n + 1, `=A${n + 2}+A${n + 3}`], [n + 2, `=A${n + 1}`], [n + 3, `=IFERROR(A${n + 1},"caught")`]);
  cases.push([`b n=${n}`, c]);
}
let ndiff = 0;
for (const [name, cells] of cases) {
  let va, vb;
  try { va = A(cells); } catch (err) { va = ['TRAP ' + err.message]; }
  try { vb = B(cells); } catch (err) { vb = ['TRAP ' + err.message]; }
  const diffs = [];
  for (let i = 0; i < Math.max(va.length, vb.length); i++) if (va[i] !== vb[i]) diffs.push(`A${cells[i]?.[0]}: ${va[i]} | ${vb[i]}`);
  if (diffs.length) ndiff++;
  const summ = (v) => { const c = {}; v.forEach(x => c[x] = (c[x] || 0) + 1); return Object.entries(c).map(([x, n]) => `${x}x${n}`).join(' '); };
  console.log(`${name}: ${diffs.length ? 'DIFF ' + diffs.length + ' cells; first: ' + diffs.slice(0, 3).join('; ') : 'same'} | a=[${summ(va)}]${diffs.length ? ' b=[' + summ(vb) + ']' : ''}`);
}
console.log(`cases differing: ${ndiff}/${cases.length}`);
