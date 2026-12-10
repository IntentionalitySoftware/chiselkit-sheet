import fs from 'fs';
const [file, x] = process.argv.slice(2);
const { instance } = await WebAssembly.instantiate(fs.readFileSync(file), {});
const e = instance.exports; const b = fs.readFileSync(x);
const p = e.alloc(b.length); new Uint8Array(e.memory.buffer, p, b.length).set(b);
console.log(x.split('/').pop(), 'in', b.length, '-> out', e.xlsx_roundtrip(p, b.length));
