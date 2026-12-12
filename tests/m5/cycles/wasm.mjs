import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";

const module = await WebAssembly.compile(readFileSync(process.argv[2]));
if (WebAssembly.Module.imports(module).length) throw Error("expected import-free engine");
for await (const line of createInterface({input: process.stdin})) {
  const {exports: w} = await WebAssembly.instantiate(module);
  const input = new TextEncoder().encode(line);
  const ptr = w.ck_alloc(input.length);
  new Uint8Array(w.memory.buffer, ptr, input.length).set(input);
  const len = w.ck_run(ptr, input.length);
  const output = new Uint8Array(w.memory.buffer, w.ck_out_ptr(), len);
  console.log(new TextDecoder("utf-8", {fatal: true}).decode(output));
}
