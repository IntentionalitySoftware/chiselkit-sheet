// M13 summary (scripts/verify-m13.sh): every host's gate report, and the same candidate reply bytes
// across hosts of one engine build. Each history's fingerprint is the SHA-256 of every candidate reply
// and digest in order. WASM in Node and in Bun run the same engine.wasm and must agree byte for byte;
// so must the native release and debug builds. WASM against native is reported, not blocking: their
// libm differs in the last place on some powers (CHIS-198; the realism rule lists <= 2 ulp drift as a
// known gap), and within one host both configurations still have to agree exactly (contract §2.3).
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const dir = process.argv[2];
const failures = [];
const seen = { wasm: new Map(), native: new Map() };
const across = new Set();
let checks = 0, ms = 0;
const files = readdirSync(dir).filter((f) => f.endsWith(".json") && f !== "worker.json").sort();
for (const file of files) {
  const report = JSON.parse(readFileSync(join(dir, file), "utf8"));
  const name = file.replace(/\.json$/, "");
  const kind = report.host.startsWith("native:") ? "native" : "wasm";
  for (const f of report.failures) failures.push(name + ": " + f);
  for (const r of report.records) {
    ms += r.ms;
    for (const v of Object.values(r.legs)) checks += v;
    if (r.failures.length) continue;
    const prior = seen[kind].get(r.id);
    if (!prior) seen[kind].set(r.id, { name, fingerprint: r.fingerprint });
    else if (prior.fingerprint !== r.fingerprint) failures.push("cross-host: " + r.id + " candidate replies differ between " + prior.name + " and " + name);
  }
}
for (const [id, w] of seen.wasm) {
  const n = seen.native.get(id);
  if (n && n.fingerprint !== w.fingerprint) across.add(id);
}
// contract §6: with the incremental path required, a host with work counters must have run every family
// that has a coverage minimum (the hosts without counters print SKIPPED)
const expect = JSON.parse(readFileSync(new URL("./expect.json", import.meta.url), "utf8"));
if (expect.incremental === "required") {
  const counted = new Set();
  for (const file of files) {
    const report = JSON.parse(readFileSync(join(dir, file), "utf8"));
    if (report.counters?.modes?.includes("incremental")) for (const r of report.records) if (r.work?.counted) counted.add(r.family);
  }
  const missing = Object.keys(expect.minIncremental).filter((f) => !counted.has(f));
  if (missing.length) failures.push("coverage: no host with work counters ran " + missing.join(", ") + " (expect.json incremental is required)");
}
const expected = readdirSync(dir).filter((f) => f.endsWith(".log")).length;
if (files.length !== expected) failures.push("only " + files.length + " of " + expected + " gate runs wrote a report (see " + dir + "/*.log)");
for (const f of failures) console.log("M13 FAIL " + f);
console.log("M13 WASM against native (reported, not blocking): " + across.size + " of " + seen.wasm.size + " histories differ" +
  (across.size ? " (" + [...across].join(", ") + ")" : ""));
console.log("M13 summary: " + files.length + " runs, " + seen.wasm.size + " histories, " + checks + " checks, " + (ms / 1000).toFixed(0) + " s summed; " + failures.length + " failures");
process.exitCode = failures.length ? 1 : 0;
