// node tests/m9b/pristine_memory.mjs <glue.js> < request.json -> {"cells": ..., "bytes": ...}
// The M9 pristine WASM driver (crates/diff-harness/m9) on one fresh instance, plus its linear
// memory after the evaluation (WASM memory only grows, so this is its high-water mark).
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const glue = pathToFileURL(process.argv[2]);
const { initSync, evaluate } = await import(glue);
const exports = initSync({ module: readFileSync(new URL("m9_pristine_bg.wasm", glue)) });
const { cells } = JSON.parse(evaluate(readFileSync(0, "utf8")));
process.stdout.write(JSON.stringify({ cells, bytes: exports.memory.buffer.byteLength }) + "\n");
