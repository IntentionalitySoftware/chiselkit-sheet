import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {sessions} from "./abi.mjs";

const paths = process.argv.slice(2);
assert.equal(paths.length, 5);
for (const path of paths) {
  const module = new WebAssembly.Module(readFileSync(path));
  const session = WebAssembly.Module.exports(module)
    .filter(({name}) => name.startsWith("ck_session")).map(({name}) => name).sort();
  assert.deepEqual(session, path.endsWith("/tier3_xlsx.wasm") ? ["ck_session", "ck_session_version"] : [], path);
  if (!session.length) continue;
  function growth(fixture) {
    const call = sessions(module);
    const initial = call.memory.buffer.byteLength;
    const file = readFileSync(new URL(`fixtures/lookup-${fixture}.xlsx`, import.meta.url));
    const request = JSON.stringify({op:"open", clock_ms:"0", seed:"0"});
    const {result} = call({request, file});
    assert.equal(typeof result.ok.handle, "string");
    return call.memory.buffer.byteLength - initial;
  }
  const bounded = growth("bounded"), whole = growth("whole");
  console.log(`M8 WASM open memory growth: bounded=${bounded} B whole=${whole} B`);
  assert(whole <= bounded + 16 * 1024 * 1024, "whole-column materialization in production WASM");
}
