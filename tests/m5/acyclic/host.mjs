import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { check } from "./check.mjs";
import { run } from "../wasm/runner.mjs";

const [mode, input, oracle, candidate] = process.argv.slice(2);
const cases = JSON.parse(readFileSync(input, "utf8"));
const jsonl = path => readFileSync(path, "utf8").trimEnd().split("\n").map(JSON.parse);
let ref, actual = null;
if (mode === "native") {
  const refs = jsonl(oracle);
  if (refs.length !== cases.length) throw Error("incomplete native upstream");
  ref = (_, i) => refs[i];
  if (candidate) {
    const results = jsonl(candidate);
    if (results.length !== cases.length) throw Error("incomplete native candidate");
    actual = (_, i) => results[i];
  }
} else {
  const glue = pathToFileURL(oracle);
  const { evaluate, initSync } = await import(glue);
  initSync({ module: readFileSync(new URL("m5_upstream_wasm_bg.wasm", glue)) });
  ref = q => JSON.parse(evaluate(JSON.stringify(q)));
  if (candidate) {
    const module = new WebAssembly.Module(readFileSync(candidate));
    actual = q => JSON.parse(run(module, q));
  }
}
console.log(`${cases.length} snapshots, ${check(cases, ref, actual, mode === "wasm")} typed cells`);
