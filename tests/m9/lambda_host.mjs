// The M8 session protocol (tests/m8/node.mjs) on Node or Bun, with a stack headroom fraction.
//   node|bun tests/m9/lambda_host.mjs <module.wasm> <fraction>
import {readFileSync} from "node:fs";
import {createInterface} from "node:readline";
import {sessions} from "../m8/abi.mjs";
import {eaten} from "./stack_eater.mjs";

const call = eaten(sessions(new WebAssembly.Module(readFileSync(process.argv[2]))), Number(process.argv[3] ?? 0));
for await (const line of createInterface({input: process.stdin, crlfDelay: Infinity})) {
  console.log(JSON.stringify(call(JSON.parse(line))));
}
