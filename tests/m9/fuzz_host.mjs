// Lean M8 session host for the M9 fuzz WASM leg (tests/m9/fuzz_wasm.py): the line protocol of
// tests/m8/node.mjs, but each response's bytes are written through as they leave the module,
// never parsed and re-serialised, so a 100 MB apply diff at the 1E6-cell cap costs the harness
// no extra copies under the 4 GiB address-space limit.
//   node tests/m9/fuzz_host.mjs <module.wasm>
import {readFileSync, writeSync} from "node:fs";
import {createInterface} from "node:readline";

const module = new WebAssembly.Module(readFileSync(process.argv[2]));
if (WebAssembly.Module.imports(module).length !== 0) throw Error("unexpected WASM imports");
const api = new WebAssembly.Instance(module).exports;
if (api.ck_session_version() !== 1) throw Error("expected session ABI 1");
const utf8 = new TextEncoder();
const open = utf8.encode('{"result":');
const close = utf8.encode("}\n");

function write(bytes) {
  for (let done = 0; done < bytes.length;) done += writeSync(1, bytes, done);
}

for await (const line of createInterface({input: process.stdin, crlfDelay: Infinity})) {
  const {request, file} = JSON.parse(line);
  const bytes = utf8.encode(request);
  const ptr = api.ck_alloc(bytes.length + file.length) >>> 0;
  const view = new Uint8Array(api.memory.buffer);
  view.set(bytes, ptr);
  view.set(file, ptr + bytes.length);
  const length = api.ck_session(ptr, bytes.length, file.length) >>> 0;
  const offset = api.ck_out_ptr() >>> 0;
  const out = new Uint8Array(api.memory.buffer, offset, length);
  if (out[0] === 80 && out[1] === 75) throw Error("unexpected file output in the fuzz leg");
  write(open);
  write(out);
  write(close);
}
