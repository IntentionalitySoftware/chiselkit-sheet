import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const url = pathToFileURL(process.argv[2]);
const bytes = readFileSync(new URL('cycles_probe_bg.wasm', url));
const wasmModule = new WebAssembly.Module(bytes);
let mod = await import(url);
mod.initSync({ module: wasmModule });
const n = mod.case_count();
const lines = [];
for (let i = 0; i < n; i++) {
  try {
    lines.push(mod.run_one(i));
  } catch (e) {
    lines.push(`case-${i} TRAP ${String(e).split('\n')[0]}`);
    // A trap can leave the instance corrupt: start a fresh one.
    mod = await import(url + '?i=' + i);
    mod.initSync({ module: wasmModule });
  }
}
console.log(lines.join('\n'));
