import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { run } from "./runner.mjs";

assert.equal(process.versions.node, "24.22.3", "update the pinned ICU zone inventory with Node");
const glue = pathToFileURL(process.argv[2]);
const { initSync, evaluate } = await import(glue);
initSync({ module: readFileSync(new URL("m5_upstream_wasm_bg.wasm", glue)) });
const candidate = new WebAssembly.Module(readFileSync(process.argv[3]));
const names = readFileSync(new URL("./icu-zone-ids.txt", import.meta.url), "utf8").trim().split("\n");
const zones = new Set(names);
assert.equal(zones.size, 637);
for (const zone of Intl.supportedValuesOf("timeZone")) assert.ok(zones.has(zone), zone);
for (let i = 0; i < 24 * 60; i++) {
  const hh = String(Math.floor(i / 60)).padStart(2, "0");
  const mm = String(i % 60).padStart(2, "0");
  for (const sign of ["+", "-"]) zones.add(`${sign}${hh}:${mm}`);
}

const ids = [...zones];
for (let year = 2024; year <= 2030; year++) {
  for (const month of [0, 6]) {
    const clock_ms = Date.UTC(year, month, 15, 7, 30);
    for (let start = 0; start < ids.length; start += 128) {
      const chunk = ids.slice(start, start + 128);
      const ops = chunk.map((zone, i) => ({
        op: "set", sheet_id: 1, row: i + 1, col: 1, input: `=NOW("${zone}")`,
      }));
      const request = { batches: [{ clock_ms, ops, seed: 41 }] };
      const pristine = JSON.parse(evaluate(JSON.stringify(request)));
      const actual = JSON.parse(run(candidate, request));
      assert.ok(actual.diffs[0].Ok, JSON.stringify(actual.diffs[0].Err));
      for (const result of [pristine, actual]) {
        assert.equal(result.cells.length, chunk.length);
        result.cells.sort((a, b) => a.row - b.row);
      }
      for (const [i, cell] of pristine.cells.entries()) {
        const context = `${chunk[i]} at ${new Date(clock_ms).toISOString()}`;
        assert.equal(cell.row, i + 1, context);
        assert.equal(cell.value[0], "number", `oracle rejected ${context}`);
        assert.deepEqual(actual.cells[i], cell, context);
      }
    }
  }
}
console.log(`tz offset parity: ${ids.length} zone IDs × 14 UTC instants`);
