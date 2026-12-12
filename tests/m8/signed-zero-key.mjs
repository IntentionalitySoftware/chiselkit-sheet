// node tests/m8/signed-zero-key.mjs target/m5/wasm/tier3_xlsx.wasm
// UNIQUE (spill_functions.rs CellKey) and MODE (mode_functions.rs find_modes)
// key numbers by f64::to_bits, so ROUND(-0.1,0), which is -0.0, and 0 are two
// values there although they compare equal everywhere else (MATCH finds one
// with the other). Excel has a single zero: one unique row, and a mode of 0.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { sessions } from "./abi.mjs";

const send = sessions(new WebAssembly.Module(readFileSync(process.argv[2])));
const call = (op, fields) => send({ request: JSON.stringify({ op, ...fields }), file: [] }).result.ok;
const host = { clock_ms: "0", seed: "1" };
const { handle } = call("create", host);
const cases = [
  ["=MATCH(0,VSTACK(ROUND(-0.1,0)),0)", ["number", "3ff0000000000000"]],
  ["=ROWS(UNIQUE(VSTACK(0,ROUND(-0.1,0))))", ["number", "3ff0000000000000"]],
  ["=MODE.SNGL(0,ROUND(-0.1,0),3,3)", ["number", "0000000000000000"]],
];
call("apply", { handle, edits: cases.map(([input], i) => ({ ref: `A${i + 1}`, input })), ...host });
const got = call("read", { handle, ref: "A1:A3", limit: 3, formulas: false }).values.map(row => row[0]);
assert.deepEqual(got, cases.map(([, want]) => want));
console.log("signed-zero-key OK");
