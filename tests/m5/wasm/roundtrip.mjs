import { readFileSync, writeFileSync } from "node:fs";

const module = new WebAssembly.Module(readFileSync(process.argv[2]));
const bytes = readFileSync(process.argv[3]);
const { exports: e } = new WebAssembly.Instance(module, {});
const ptr = e.ck_alloc(bytes.length);
new Uint8Array(e.memory.buffer, ptr, bytes.length).set(bytes);
const len = e.ck_xlsx_roundtrip(ptr, bytes.length);
if (process.argv[5] === "--expect-rejected") {
  if (len !== 0) throw Error(`Expected XLSX admission to reject depth 65, got ${len} bytes`);
  process.exit(0);
}
if (len <= 0) throw Error("XLSX import/evaluation/export failed");
writeFileSync(process.argv[4], new Uint8Array(e.memory.buffer, e.ck_out_ptr(), len));
