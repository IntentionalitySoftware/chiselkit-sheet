import { readFileSync, writeFileSync } from "node:fs";
import { brotliCompressSync, constants as c } from "node:zlib";

const file = process.argv[2];
if (process.versions.brotli !== "1.2.1") throw Error("size ratchet requires Brotli 1.2.1");
const bytes = readFileSync(file);
const module = new WebAssembly.Module(bytes);
const imports = WebAssembly.Module.imports(module);
if (imports.length) throw Error(`unexpected imports: ${JSON.stringify(imports)}`);
const exports = WebAssembly.Module.exports(module);
for (const [name, kind] of [["memory","memory"], ["ck_alloc","function"],
                            ["ck_run","function"], ["ck_out_ptr","function"]]) {
  if (!exports.some(e => e.name === name && e.kind === kind)) throw Error(`missing ${kind} ${name}`);
}
if (exports.some(e => e.name === "ck_xlsx_roundtrip" && e.kind === "function") !==
    (process.argv[3] === "xlsx")) throw Error("XLSX capability export mismatch");
const compressed = brotliCompressSync(bytes, { params: {
  [c.BROTLI_PARAM_MODE]: c.BROTLI_MODE_GENERIC, [c.BROTLI_PARAM_QUALITY]: 11,
  [c.BROTLI_PARAM_LGWIN]: 24,
}});
writeFileSync(file + ".br", compressed);
console.log(compressed.length);
