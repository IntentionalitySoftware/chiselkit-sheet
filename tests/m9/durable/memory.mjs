// node memory.mjs tier3_xlsx.wasm '<edits JSON>' A1 -> {"value":..., "bytes":...}
// One fresh production session instance: create, apply the edits, read one cell,
// and report the instance's linear memory (its high-water mark).
import { readFileSync } from "node:fs";
import { sessions } from "../../m8/abi.mjs";

const [wasm, edits, ref] = process.argv.slice(2);
const call = sessions(new WebAssembly.Module(readFileSync(wasm)));
const ok = (op, fields) => {
  const { result } = call({ request: JSON.stringify({ op, ...fields }), file: [] });
  if (!("ok" in result)) throw Error(JSON.stringify(result));
  return result.ok;
};
const host = { clock_ms: "0", seed: "1" };
const { handle } = ok("create", host);
ok("apply", { handle, edits: JSON.parse(edits), ...host });
const value = ok("read", { handle, ref, limit: 1, formulas: false }).values[0][0];
console.log(JSON.stringify({ value, bytes: call.memory.buffer.byteLength }));
