// node tests/m8/nan-replay.mjs target/m5/wasm/tier3_xlsx.wasm qemu-aarch64-static -L /usr/aarch64-linux-gnu /path/to/arm64/node
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { sessions } from "./abi.mjs";

const [, script, wasm, runner, ...args] = process.argv;
const send = sessions(new WebAssembly.Module(readFileSync(wasm)));
function call(op, fields) {
  const { result } = send({ request: JSON.stringify({ op, ...fields }), file: [] });
  assert.ok("ok" in result, JSON.stringify(result));
  return result.ok;
}
function read(handle) {
  return call("read", { handle, ref: "A1:A2", limit: 2, formulas: false }).values;
}

if (runner === "--restore") {
  const { handle } = call("restore", JSON.parse(readFileSync(0, "utf8")));
  process.stdout.write(JSON.stringify({ arch: process.arch, values: read(handle) }));
} else {
  const host = { clock_ms: "0", seed: "41" };
  const { handle, base } = call("create", host);
  const edits = [1, 2].map(n => ({
    ref: `A${n}`, input: `=LET(x,ACOS({${n}}),ROWS(UNIQUE(VSTACK(x,ABS(x)))))`,
  }));
  const { delta } = call("apply", { handle, edits, ...host });
  const live = read(handle);
  const replay = JSON.parse(execFileSync(runner, [...args, script, wasm, "--restore"], {
    input: JSON.stringify({ base, deltas: [delta] }),
  }));
  assert.notEqual(process.arch, replay.arch);
  assert.deepEqual(live[0], [["number", "3ff0000000000000"]]);
  assert.deepEqual(replay.values[0], live[0]);
  assert.deepEqual(replay.values[1], live[1]);
}
