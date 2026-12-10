// node scripts/sizes.mjs <file>... -> raw / gzip -9 / brotli q11 bytes
import { readFileSync, statSync } from "node:fs";
import { brotliCompressSync, gzipSync, constants } from "node:zlib";
const rows = [];
for (const f of process.argv.slice(2)) {
  const b = readFileSync(f);
  rows.push({ file: f, raw: statSync(f).size, gzip: gzipSync(b, { level: 9 }).length, brotli: brotliCompressSync(b, { params: { [constants.BROTLI_PARAM_QUALITY]: 11 } }).length });
}
console.log(JSON.stringify(rows, null, 2));
