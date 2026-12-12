import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";

const artifact = process.argv[2] ?? "target/m5/wasm/tier3_xlsx.wasm";
const module = new WebAssembly.Module(readFileSync(artifact));
const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });

function start() {
  const api = new WebAssembly.Instance(module).exports;
  assert.equal(api.ck_session_version(), 1);
  return (request, file = new Uint8Array()) => {
    const json = encoder.encode(JSON.stringify(request));
    const ptr = api.ck_alloc(json.length + file.length) >>> 0;
    const input = new Uint8Array(api.memory.buffer, ptr, json.length + file.length);
    input.set(json);
    input.set(file, json.length);
    const length = api.ck_session(ptr, json.length, file.length) >>> 0;
    const bytes = new Uint8Array(api.memory.buffer, api.ck_out_ptr() >>> 0, length).slice();
    if (request.op === "export" && bytes[0] === 0x50 && bytes[1] === 0x4b) return bytes;
    const response = JSON.parse(decoder.decode(bytes));
    if (response.error) throw new Error(`${request.op}: ${response.error}`);
    return response.ok;
  };
}

function read(call, handle, ref) {
  const { values, formulas } = call({ op: "read", handle, ref, limit: 1, formulas: true });
  const [type, bits] = values[0][0];
  assert.equal(type, "number");
  return { value: Buffer.from(bits, "hex").readDoubleBE(), bits, formula: formulas[0][0] };
}

mkdirSync("target", { recursive: true });
const directory = mkdtempSync("target/revenue-");
const load = { op: "open", clock_ms: "1704067200000", seed: "9007199254740993" };
for (const [version, initial, edited] of [["v1", "1157.625", "1259.712"], ["v2", "2315.250", "2519.424"]]) {
  const original = `tests/m8/fixtures/revenue-${version}.xlsx`;
  const journal = `${directory}/${version}.json`;
  let call = start();
  const { handle, base } = call(load, readFileSync(original));
  const target = call({ op: "resolve", handle, ref: "GrowthRate" });
  assert.equal(read(call, handle, "GrowthRate").value, 0.05);
  const before = read(call, handle, "Year3Revenue");
  assert.equal(before.value.toFixed(3), initial);
  const { delta, diff } = call({
    op: "apply", handle, clock_ms: "1704153600000", seed: "9223372036854775807",
    edits: [{ ref: "GrowthRate", input: "8%" }],
  });
  writeFileSync(journal, JSON.stringify({ base, deltas: [delta] }), { flag: "wx", flush: true });
  assert.equal(diff.changed_inputs[0].row, target.top);
  const after = read(call, handle, "Year3Revenue");
  assert.equal(after.value.toFixed(3), edited);
  assert.deepEqual(diff.recomputed_dependents[0].after, ["number", after.bits]);
  assert.equal(after.formula, before.formula);

  call = start();
  const saved = JSON.parse(readFileSync(journal, "utf8"));
  const restored = call({ op: "restore", ...saved }, readFileSync(original)).handle;
  assert.equal(read(call, restored, "GrowthRate").value, 0.08);
  assert.deepEqual(read(call, restored, "Year3Revenue"), after);
  const output = `${directory}/${version}.xlsx`;
  writeFileSync(output, call({ op: "export", handle: restored }));
  call({ op: "close", handle: restored });
  const reopened = call(load, readFileSync(output)).handle;
  assert.deepEqual(read(call, reopened, "Year3Revenue"), after);
  call({ op: "close", handle: reopened });
  console.log(`${version} ${target.canonical}: 5% → 8%; Year3Revenue ${initial} → ${edited}; ${output}`);
}
