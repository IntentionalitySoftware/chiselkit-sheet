// Mock session host for the M9 fuzz WASM-leg controls (tests/m9/fuzz_wasm.py).
// Speaks the tests/m8/node.mjs line protocol with a canned engine: every formula
// answers 1 in A1, and a formula ending in "()" is refused. On the trigger
// formula it injects one fault:
//   trap      a real WebAssembly trap (unreachable) inside a call, uncaught
//   alloc     a 6 GiB buffer, which the 4 GiB address-space limit must refuse
//   hang      never answers
//   slow      answers after VALUE milliseconds
//   slow-once answers after 3,500 ms the first time (when the file VALUE does not exist yet,
//             which it then creates), at once afterwards: a call slowed only by a loaded runner
//   mismatch  A1 is the next float after 1
//   nan       A1 is a NaN
//   value     A1 is VALUE (a JSON cell value)
//   none      no fault
// Usage: node fuzz_mock.mjs FAULT TRIGGER [VALUE]
import {existsSync, writeFileSync} from "node:fs";
import {createInterface} from "node:readline";

const [fault, trigger, value] = process.argv.slice(2);
const ONE = "3ff0000000000000";
const UNREACHABLE = new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0, 1, 4, 1, 96, 0, 0, 3, 2, 1, 0,
  7, 5, 1, 1, 116, 0, 0, 10, 5, 1, 3, 0, 0, 11]);
let formula = "";

function a1() {
  if (formula !== trigger) return ["number", ONE];
  if (fault === "mismatch") return ["number", "3ff0000000000001"];
  if (fault === "nan") return ["number", "7ff8000000000000"];
  if (fault === "value") return JSON.parse(value);
  return ["number", ONE];
}

function handle(request) {
  switch (request.op) {
    case "create":
      return {ok: {handle: "1", base: {}}};
    case "close":
      return {ok: {}};
    case "apply": {
      const edit = request.edits.find((e) => e.ref === "A1");
      if (!edit) return {ok: {diff: {}, delta: {}}};
      if (edit.input.endsWith("()")) return {error: "InvalidEdit"};
      formula = edit.input;
      if (formula === trigger && fault === "trap")
        new WebAssembly.Instance(new WebAssembly.Module(UNREACHABLE)).exports.t();
      if (formula === trigger && fault === "alloc") {
        const huge = new Uint8Array(6 * 2 ** 30);
        huge[huge.length - 1] = 1;
      }
      if (formula === trigger && fault === "hang") for (;;);
      if (formula === trigger && fault === "slow")
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, Number(value));
      if (formula === trigger && fault === "slow-once" && !existsSync(value)) {
        writeFileSync(value, "");
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 3500);
      }
      return {ok: {diff: {tx_id: "2"}, delta: {}}};
    }
    case "read":
      return {ok: {rows: 1, cols: 1, values: [[a1()]]}};
    default:
      return {error: "InvalidRequest"};
  }
}

for await (const line of createInterface({input: process.stdin, crlfDelay: Infinity})) {
  const {request} = JSON.parse(line);
  console.log(JSON.stringify({result: handle(JSON.parse(request))}));
}
