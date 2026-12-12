import {readFileSync} from "node:fs";
import {createInterface} from "node:readline";
import {sessions} from "./abi.mjs";

const call = sessions(new WebAssembly.Module(readFileSync(process.argv[2])));
for await (const line of createInterface({input: process.stdin, crlfDelay: Infinity})) {
  console.log(JSON.stringify(call(JSON.parse(line))));
}
