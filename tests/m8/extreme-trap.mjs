// node tests/m8/extreme-trap.mjs target/m5/wasm/tier3_xlsx.wasm
// Finite (or array-produced infinite) arguments that make the engine panic,
// which aborts the whole WASM instance with an `unreachable` trap. Excel
// answers each with an error value. Every case gets its own instance.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { sessions } from "./abi.mjs";

const module = new WebAssembly.Module(readFileSync(process.argv[2]));
const NUM = ["error", "#NUM!"];
const VALUE = ["error", "#VALUE!"];
const cases = [
  // serial_to_ymd adds the serial as chrono TimeDelta::days, which panics out
  // of range. Also DAY, MONTH, YEAR, WEEKDAY, WEEKNUM, ISOWEEKNUM, EDATE,
  // EOMONTH, DATEDIF, DAYS360, NETWORKDAYS, WORKDAY, YEARFRAC, ACCRINTM, TBILL*.
  ["formatter/dates.rs serial_to_ymd via chrono lib.rs:730", "=DAY(-1E16)", NUM],
  // format! width beyond u16: "Formatting argument out of range". Excel's
  // FIXED and DOLLAR refuse more than 127 decimals.
  ["string_format.rs:47 DOLLAR", "=DOLLAR(2,1E5)", VALUE],
  // statrs beta_reg unwrap, reached by a finite scalar (Excel: about 1E-308).
  ["statrs function/beta.rs:131 F.DIST.RT", "=F.DIST.RT(1E308,2,2)", null],
  // statrs gamma unwrap on an infinite mean from array arithmetic.
  ["statrs function/gamma.rs:173 POISSON.DIST", "=POISSON.DIST(2,{1E308}*10,TRUE)", NUM],
  // A saturated negative index (i64::MIN) overflows its absolute value into
  // an out-of-bounds index; CHOOSECOLS fails the same way at line 53.
  ["choosecols_chooserows.rs:99 CHOOSEROWS", "=CHOOSEROWS(2,-1E308)", VALUE],
  // The result is allocated before its size is checked against the sheet:
  // 1E9 rows is 24 GB, so the allocator aborts. Excel answers with an error
  // (which one is not yet checked against Excel), so only the trap is asserted.
  ["expand.rs EXPAND allocation", "=EXPAND(2,1E9)", null],
  ["wrapcols_wraprows.rs WRAPROWS allocation", "=WRAPROWS(SEQUENCE(1,3),1E9)", null],
];

const failures = [];
for (const [site, input, want] of cases) {
  const send = sessions(module);
  const call = (op, fields) => send({ request: JSON.stringify({ op, ...fields }), file: [] }).result.ok;
  let got;
  try {
    const host = { clock_ms: "0", seed: "1" };
    const { handle } = call("create", host);
    call("apply", { handle, edits: [{ ref: "A1", input }], ...host });
    got = call("read", { handle, ref: "A1", limit: 1, formulas: false }).values[0][0];
    if (want) assert.deepEqual(got, want);
  } catch (error) {
    failures.push(`${site}: ${input} -> ${got ? JSON.stringify(got) : String(error).split("\n")[0]}`);
  }
}
assert.deepEqual(failures, []);
console.log(`extreme-trap: ${cases.length} cases OK`);
