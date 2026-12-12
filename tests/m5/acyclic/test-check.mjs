import assert from "node:assert/strict";
import { check } from "./check.mjs";

const cell = { sheet_id: 1, row: 1, col: 1 };
const value = ["number", "3fd3333333333334"];
const cases = [{ name: "probe", request: { batches: [{ ops: [{ ...cell, op: "set", input: "=0.1+0.2" }] }] } }];
const oracle = () => ({ sheets: [[1, "Sheet1"]], cells: [{ ...cell, value }] });
const score = cells => check(cases, oracle, () => ({ ...oracle(), cells, diffs: [{ Ok: { tx_id: 1 } }] }), false);
assert.equal(score(oracle().cells), 1);
assert.throws(() => score([{ ...cell, value: ["number", "3fd3333333333333"] }]), /probe 1,1,1/);
assert.throws(() => score([]), /probe 1,1,1/);
assert.throws(() => score([...oracle().cells, { ...cell, row: 2, value }]), /probe 1,2,1/);
