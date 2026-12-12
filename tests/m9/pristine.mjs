// Pristine WASM register driver: node tests/m9/pristine.mjs <glue.js> < request.json
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const glue = pathToFileURL(process.argv[2]);
const { initSync, evaluate } = await import(glue);
initSync({ module: readFileSync(new URL("m9_pristine_bg.wasm", glue)) });
process.stdout.write(evaluate(readFileSync(0, "utf8")) + "\n");
