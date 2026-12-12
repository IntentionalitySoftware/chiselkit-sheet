// node tests/m8/multinomial-hang.mjs target/m5/wasm/tier3_xlsx.wasm
// MULTINOMIAL truncates each argument to u64 (1E308 saturates to u64::MAX)
// and then loops once per unit, so one cell keeps the engine busy forever.
// Excel returns #NUM! at once for arguments this large.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { sessions } from "./abi.mjs";

const [, script, wasm, input] = process.argv;
if (input) {
  const send = sessions(new WebAssembly.Module(readFileSync(wasm)));
  const call = (op, fields) => send({ request: JSON.stringify({ op, ...fields }), file: [] }).result.ok;
  const host = { clock_ms: "0", seed: "1" };
  const { handle } = call("create", host);
  call("apply", { handle, edits: [{ ref: "A1", input }], ...host });
  process.stdout.write(JSON.stringify(call("read", { handle, ref: "A1", limit: 1, formulas: false }).values[0][0]));
} else {
  const run = input => {
    try {
      return JSON.parse(execFileSync(process.execPath, [script, wasm, input], { timeout: 10_000 }));
    } catch (error) {
      return error.signal ? `killed after 10 s (${error.signal})` : String(error);
    }
  };
  assert.deepEqual(run("=MULTINOMIAL(2,3)"), ["number", "4024000000000000"]);
  assert.deepEqual(run("=MULTINOMIAL(1E308,2)"), ["error", "#NUM!"]);
  console.log("multinomial-hang OK");
}
