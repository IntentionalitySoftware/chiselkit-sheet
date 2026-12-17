// CF: after a trapped xlsx import, what does the same workbook id answer?
import { readFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
const { url, key } = JSON.parse(readFileSync(process.argv[2], "utf8"));
const post = async (b) => (await fetch(url, { method: "POST", headers: { "x-ceiling-key": key }, body: JSON.stringify(b) })).json();
const wb = "wb_" + randomBytes(16).toString("hex");
const x = readFileSync(process.argv[3]).toString("base64");
const csv = "id,region,amount\n1,East,10\n";
const show = (l, r) => console.log(l, JSON.stringify(r).slice(0, 260));
show("open xlsx", await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: x } } }] }));
show("diag", await post({ op: "diag", wb, what: "sql" }));
show("head+read", await post({ op: "seq", wb, keepGoing: true, calls: [{ method: "head", input: {} }, { method: "read", input: { ref: "A1:C2", limit: 6 } }] }));
show("open xlsx again", await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "xlsx", bytes: { $b64: x } } }] }));
show("open csv same id", await post({ op: "seq", wb, calls: [{ method: "open", input: { format: "csv", bytes: { $bytes: csv } } }] }));
