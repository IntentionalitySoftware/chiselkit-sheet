// node tests/m8/nan-excel.mjs target/m5/wasm/tier3_xlsx.wasm
// In Excel, ACOS of an out-of-domain array element is the error #NUM!, so the
// array {#NUM!} propagates, is caught by IFERROR and is seen by ISERROR.
// IronCalc keeps a NaN number in the array instead; it becomes #NUM! only when
// stored in a cell, so these formulas see a number (or the text "NaN").
// LibreOffice 24.2 agrees with the expected values below.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { sessions } from "./abi.mjs";

const send = sessions(new WebAssembly.Module(readFileSync(process.argv[2])));
const call = (op, fields) => send({ request: JSON.stringify({ op, ...fields }), file: [] }).result.ok;
const NUM = ["error", "#NUM!"];
const cases = [
  ['=ACOS({2})&""', NUM],
  ['=TEXTJOIN(",",TRUE,ACOS({2;0.5}))', NUM],
  ['=CONCAT(ACOS({2}))', NUM],
  ['=TEXT(ACOS({2}),"0")', NUM],
  ["=MEDIAN(ACOS({2;1;1}))", NUM],
  ["=MAX(ACOS({2;0.5}))", NUM],
  ["=RANK.EQ(1,ACOS({2;0.5}))", NUM],
  ["=COUNT(ACOS({2;0.5}))", ["number", "3ff0000000000000"]],
  ["=ISERROR(ACOS({2}))", ["boolean", true]],
  ["=ISNUMBER(ACOS({2}))", ["boolean", false]],
  ['=IFERROR(ACOS({2}),"e")', ["text", "e"]],
];
const host = { clock_ms: "0", seed: "1" };
const { handle } = call("create", host);
const edits = cases.map(([input], i) => ({ ref: `A${i + 1}`, input }));
call("apply", { handle, edits, ...host });
const got = call("read", { handle, ref: `A1:A${cases.length}`, limit: cases.length, formulas: false }).values;
const wrong = cases.flatMap(([input, want], i) =>
  JSON.stringify(got[i][0]) === JSON.stringify(want) ? [] : [`${input}: ${JSON.stringify(got[i][0])}, Excel ${JSON.stringify(want)}`]);
assert.deepEqual(wrong, []);
console.log(`nan-excel: ${cases.length} cases OK`);
