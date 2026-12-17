// local only: values of the spill area after importing each file (synthetic data)
import { readFileSync } from "node:fs";
const [base, dir, ...files] = process.argv.slice(2);
for (const f of files) {
  const wb = "wb_" + [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
  const anchor = f.startsWith("acol.") ? "C1:C4" : "E1:G4";
  const body = { op: "seq", wb, values: true, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: readFileSync(dir + "/" + f).toString("base64") } } }, { method: "read", input: { ref: anchor, limit: 50, spills: true, formulas: true } }] };
  const r = await (await fetch(base, { method: "POST", headers: { "x-ceiling-key": "local" }, body: JSON.stringify(body) })).json();
  if (!Array.isArray(r) || !r[1]) { console.log(f, JSON.stringify(r).slice(0, 300)); continue; }
  console.log(f, JSON.stringify(r[1]?.values), JSON.stringify(r[1]?.spills?.[0]?.[0]), r[1]?.code ?? "");
}
