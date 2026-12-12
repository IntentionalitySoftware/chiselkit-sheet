import { createInterface } from "node:readline";
import { readFileSync } from "node:fs";
import { run } from "./wasm/runner.mjs";

const mod = new WebAssembly.Module(readFileSync(process.argv[2]));
for await (const line of createInterface({ input: process.stdin })) {
  console.log(await run(mod, JSON.parse(line)));
}
