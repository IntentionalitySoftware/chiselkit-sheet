import { readFileSync } from "node:fs";
import { run } from "./runner.mjs";

const module = new WebAssembly.Module(readFileSync(process.argv[2]));
const requests = JSON.parse(readFileSync(process.argv[3], "utf8"));
process.stdout.write(JSON.stringify(requests.map(request => run(module, request))));
