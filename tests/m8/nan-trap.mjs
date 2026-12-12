// node tests/m8/nan-trap.mjs target/m5/wasm/tier3_xlsx.wasm
// An array element that is NaN (here ACOS of an out-of-domain array constant)
// must not abort the module. In Excel each such element is #NUM!, which the
// statistical functions below propagate. Every case gets its own instance,
// because a trap leaves the instance unusable.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { sessions } from "./abi.mjs";

const module = new WebAssembly.Module(readFileSync(process.argv[2]));
const nan = (body, vector = "0,x,0,0,0,0,0,0,0,0,1,0,0,2,x,0,0,0,0,0,0") =>
  `=LET(x,ACOS({2}),a,VSTACK(${vector}),${body})`;
const descending = "0,x,0,0,0,0,0,0,0,0,-1,0,0,-2,x,0,0,0,0,0,0";
const NUM = ["error", "#NUM!"];
const cases = [
  // std sort_by with partial_cmp().unwrap_or(Equal): not a total order once a
  // NaN is present, so Rust's sort panics (panic = abort, an `unreachable` trap).
  ["count_and_average.rs:604 MEDIAN", nan("MEDIAN(a)"), NUM],
  ["count_and_average.rs:965 LARGE", nan("LARGE(a,1)", descending), NUM],
  ["count_and_average.rs:1077 SMALL", nan("SMALL(a,1)"), NUM],
  ["percentile.rs:44 PERCENTILE.INC", nan("PERCENTILE.INC(a,0.5)"), NUM],
  ["percentile.rs:44 QUARTILE.INC", nan("QUARTILE.INC(a,1)"), NUM],
  ["percentile.rs:44 PERCENTRANK.EXC", nan("PERCENTRANK.EXC(a,1)"), NUM],
  ["trimmean.rs:40 TRIMMEAN", nan("TRIMMEAN(a,0.1)"), NUM],
  ["frequency.rs:67 FREQUENCY", nan("ROWS(FREQUENCY(1,a))"), null],
  ["spill_functions.rs SORT", nan("ROWS(SORT(a))"), null],
  ["spill_functions.rs SORTBY", nan("ROWS(SORTBY(a,a))"), null],
  // statrs beta_reg unwraps Err(XOutOfRange) for a NaN statistic.
  ["fisher.rs F.TEST via statrs beta.rs:131", "=F.TEST(ACOS({2,1,3}),{1,2,3})", NUM],
  // A leading NaN makes partition_point return 0, then sorted[k - 1] underflows.
  ["percentile.rs:287 PERCENTRANK.INC", "=PERCENTRANK.INC(ACOS({2,0.5}),1)", NUM],
  // A 1x1 array argument becomes a scalar NaN without the evaluator's
  // non-finite check, and statrs panics on it (assert or unwrap).
  ["statrs distribution/beta.rs:198 BETA.INV", "=BETA.INV(ACOS({2}),2,3)", NUM],
  ["statrs normal.rs:176 NORM.S.INV", "=NORM.S.INV(ACOS({2}))", NUM],
  ["statrs students_t.rs:223 T.INV", "=T.INV(ACOS({2}),2)", NUM],
  ["statrs fisher_snedecor.rs:205 F.INV.RT", "=F.INV.RT(ACOS({2}),2,3)", NUM],
  ["statrs log_normal.rs:204 LOGNORM.INV", "=LOGNORM.INV(ACOS({2}),2,3)", NUM],
  ["statrs function/beta.rs:131 BETA.DIST", "=BETA.DIST(ACOS({2}),2,3,TRUE)", NUM],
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
console.log(`nan-trap: ${cases.length} cases OK`);
