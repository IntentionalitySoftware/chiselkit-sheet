// node tests/m8/huge-arg-hang.mjs target/m5/wasm/tier3_xlsx.wasm
// MULTINOMIAL truncates each argument to u64 (1E308 saturates to u64::MAX)
// and then loops once per unit, so one cell keeps the engine busy forever.
// FACT and FACTDOUBLE step an f64 counter by 1 or 2 up to x; past 2^53 the
// step is lost and the loop never ends. Excel returns #NUM! at once for all
// of these (FACT is #NUM! above 170). BESSELJ saturates its order to i32::MAX
// and recurses once per order: about 17 s for one cell, not an endless loop.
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
  const run = (input, timeout = 10_000) => {
    try {
      return JSON.parse(execFileSync(process.execPath, [script, wasm, input], { timeout }));
    } catch (error) {
      return error.signal ? `killed after ${timeout} ms (${error.signal})` : String(error);
    }
  };
  assert.deepEqual(run("=MULTINOMIAL(2,3)"), ["number", "4024000000000000"]);
  const hangs = ["=MULTINOMIAL(1E308,2)", "=FACT(1E308)", "=FACTDOUBLE(1E308)"]
    .map(input => [input, run(input)])
    .filter(([, got]) => JSON.stringify(got) !== JSON.stringify(["error", "#NUM!"]));
  const bessel = run("=BESSELJ(2,1E16)", 5_000);
  if (!Array.isArray(bessel)) hangs.push(["=BESSELJ(2,1E16)", bessel]);
  assert.deepEqual(hangs, []);
  console.log("huge-arg-hang OK");
}
