import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { createInterface } from "node:readline";

const glue = pathToFileURL(process.argv[2]);
const { initSync, evaluate } = await import(glue);
initSync({module: readFileSync(new URL("m5_upstream_wasm_bg.wasm", glue))});
if (process.argv[3] === "--jsonl") {
  for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
    console.log(evaluate(line));
  }
} else {
  const requests = JSON.parse(readFileSync(process.argv[3], "utf8"));
  process.stdout.write(JSON.stringify(requests.map(r => JSON.parse(evaluate(JSON.stringify(r))))));
}
