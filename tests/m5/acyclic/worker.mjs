import { check } from "./check.mjs";
import { run } from "./runner.mjs";
import { evaluate, initSync } from "./m5_upstream_wasm.js";
import upstream from "./upstream.wasm";
import candidate from "./candidate";
import cases from "./cases";

export default {
  test() {
    initSync({ module: upstream });
    const count = check(cases, q => JSON.parse(evaluate(JSON.stringify(q))),
      candidate === null ? null : q => JSON.parse(run(candidate, q)), true);
    console.log(`${cases.length} snapshots, ${count} typed cells`);
  },
};
