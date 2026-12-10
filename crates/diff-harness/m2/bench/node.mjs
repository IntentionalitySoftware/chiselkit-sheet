import { readFileSync } from 'node:fs';
import { basename } from 'node:path';
import { pathToFileURL } from 'node:url';

const [module, ...books] = process.argv.slice(2);
const url = pathToFileURL(module);
const { initSync, measure } = await import(url);
initSync({ module: readFileSync(new URL('m2_bench_bg.wasm', url)) });
for (const path of books) {
  const result = measure(readFileSync(path, 'utf8'));
  console.log(`wasm-node ${basename(path, '.json')} ${result}`);
}
