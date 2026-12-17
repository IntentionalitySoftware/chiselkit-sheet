// Synthetic workbook shapes for the ceiling measurement (CHIS-176), as one CSV each (formulas are
// "=" fields, as M2 user input). Deterministic: the same (shape, size) always gives the same bytes.
//   table   size = data rows; 12 columns, one computed column (amount = qty * price), 10 totals
//   values  size = data rows; the same table with amount typed in (10 formulas in all)
//   model   size = line items; 60 monthly columns + 5 annual totals per line, revenue lines grow
//           monthly, cost lines are a share of a revenue line, every tenth line a subtotal
//   lookup  size = shipments; 600-lane rate table, two INDEX/MATCH lookups and a cost per shipment,
//           and a 600 x 12 SUMIFS lane-by-month summary over the whole shipment table

export function col(n) {
  let s = "";
  for (let c = n; c > 0; c = Math.floor((c - 1) / 26)) s = String.fromCharCode(65 + ((c - 1) % 26)) + s;
  return s;
}

const q = (f) => (/[",\n]/.test(f) ? '"' + f.replace(/"/g, '""') + '"' : f);
const REGIONS = ["North", "South", "East", "West", "Central", "Export"];
const CHANNELS = ["Direct", "Partner", "Online", "Retail"];

function table(rows, computed) {
  const out = [];
  const last = rows + 1;
  let cells = 0, formulas = 0;
  const summary = [
    ["Total amount", "=SUM(G2:G" + last + ")"], ["Total qty", "=SUM(E2:E" + last + ")"],
    ["Average price", "=AVERAGE(F2:F" + last + ")"], ["Rows", "=COUNT(A2:A" + last + ")"],
    ["Largest", "=MAX(G2:G" + last + ")"], ["Smallest", "=MIN(G2:G" + last + ")"],
    ["North", "=SUMIF(C2:C" + last + ",N7,G2:G" + last + ")"], ["Export", "=SUMIF(C2:C" + last + ",N8,G2:G" + last + ")"],
    ["Total cost", "=SUM(H2:H" + last + ")"], ["Margin", "=O1-O9"],
  ];
  for (let r = 1; r <= last; r++) {
    let f;
    if (r === 1) f = ["id", "date", "region", "product", "qty", "price", "amount", "cost", "discount", "channel", "weight", "score"];
    else {
      const i = r - 2;
      const qty = 1 + ((i * 7) % 50), price = 5 + ((i * 13) % 997) / 10;
      f = [String(i + 1), String(46000 + (i % 365)), REGIONS[i % 6], "P" + (i % 500), String(qty), String(price),
        computed ? "=E" + r + "*F" + r : String(Math.round(qty * price * 100) / 100),
        String(Math.round(qty * price * 61) / 100), String((i % 20) / 100), CHANNELS[i % 4], String(1 + (i % 97) / 10), String(i % 1000)];
    }
    cells += 12; if (r > 1 && computed) formulas++;
    if (r <= summary.length) { f.push("", summary[r - 1][0], summary[r - 1][1]); cells += 2; formulas++; }
    out.push(f.map(q).join(","));
  }
  return { csv: out.join("\n") + "\n", facts: { cells, formulas, edit: { leaf: "E2", leafInput: "7", global: "F2", globalInput: "9.5" }, read: "A1:L" + last } };
}

function model(lines) {
  const out = [];
  let cells = 0, formulas = 0;
  const month = (m) => col(3 + m); // m = 1..60 -> D..BK
  const year = (y) => col(63 + y); // y = 1..5 -> BL..BP
  out.push(["Scenario", "1", "Inflation", "0.02"].join(",")); cells += 4;
  const head = ["Line", "Start", "Rate"];
  for (let m = 1; m <= 60; m++) head.push("M" + m);
  for (let y = 1; y <= 5; y++) head.push("Y" + y);
  out.push(head.join(",")); cells += head.length;
  for (let i = 0; i < lines; i++) {
    const r = i + 3, k = i % 10;
    const f = ["Line " + (i + 1)];
    if (k === 9) {
      f.push("=SUM(B" + (r - 9) + ":B" + (r - 1) + ")", "");
      for (let m = 1; m <= 60; m++) f.push("=SUM(" + month(m) + (r - 9) + ":" + month(m) + (r - 1) + ")");
      formulas += 61; cells += 62;
    } else if (k < 5) {
      f.push(String(1000 + ((i * 37) % 9000)), String(((i * 7) % 20 + 1) / 1000));
      f.push("=$B" + r + "*$B$1");
      for (let m = 2; m <= 60; m++) f.push("=" + month(m - 1) + r + "*(1+$C" + r + ")");
      formulas += 60; cells += 63;
    } else {
      f.push("", String(0.3 + ((i * 11) % 30) / 100));
      for (let m = 1; m <= 60; m++) f.push("=" + month(m) + (r - 5) + "*$C" + r + "*(1+$D$1)");
      formulas += 60; cells += 62;
    }
    for (let y = 1; y <= 5; y++) f.push("=SUM(" + month(12 * y - 11) + r + ":" + month(12 * y) + r + ")");
    formulas += 5; cells += 5;
    out.push(f.map(q).join(","));
  }
  return { csv: out.join("\n") + "\n", facts: { cells, formulas, edit: { leaf: "C3", leafInput: "0.015", global: "B1", globalInput: "1.05" }, read: "A1:BP" + (lines + 2) } };
}

function lookup(shipments) {
  const LANES = 600;
  const last = shipments + 1;
  const out = [];
  let cells = 0, formulas = 0;
  const rows = Math.max(last, LANES + 1);
  for (let r = 1; r <= rows; r++) {
    const f = [];
    if (r === 1) { f.push("lane", "rate", "fuel", ""); cells += 3; }
    else if (r <= LANES + 1) { const l = r - 2; f.push("L" + String(l + 1).padStart(4, "0"), String(80 + ((l * 29) % 120)), String(0.08 + ((l * 3) % 5) / 100), ""); cells += 3; }
    else f.push("", "", "", "");
    if (r === 1) { f.push("shipment", "lane", "month", "tonnes", "rate", "fuel", "cost"); cells += 7; }
    else if (r <= last) {
      const s = r - 2;
      f.push("S" + (s + 1), "L" + String(((s * 7919) % LANES) + 1).padStart(4, "0"), String((s % 12) + 1), String(1 + ((s * 13) % 400) / 10),
        "=INDEX($B$2:$B$601,MATCH(F" + r + ",$A$2:$A$601,0))", "=INDEX($C$2:$C$601,MATCH(F" + r + ",$A$2:$A$601,0))", "=H" + r + "*I" + r + "*(1+J" + r + ")");
      cells += 7; formulas += 3;
    } else f.push("", "", "", "", "", "", "");
    if (r === 1) { f.push("", "lane"); for (let m = 1; m <= 12; m++) f.push("m" + m); f.push("total"); cells += 14; }
    else if (r <= LANES + 1) {
      f.push("", "=A" + r);
      for (let m = 1; m <= 12; m++) f.push("=SUMIFS($K$2:$K$" + last + ",$F$2:$F$" + last + ",$A" + r + ",$G$2:$G$" + last + "," + m + ")");
      f.push("=SUM(N" + r + ":Y" + r + ")");
      cells += 14; formulas += 14;
    }
    while (f.length && f[f.length - 1] === "") f.pop();
    out.push(f.map(q).join(","));
  }
  return { csv: out.join("\n") + "\n", facts: { cells, formulas, edit: { leaf: "H2", leafInput: "12.5", global: "C2", globalInput: "0.24" }, read: "A1:Z" + rows } };
}

// caps: a workbook at today's published caps (size ignored): a 384-line model (24,960 formulas) and a
// 12-column typed-in table below it, 99,9xx populated cells in all
function caps() {
  const m = model(384);
  const lines = m.csv.trimEnd().split("\n");
  let cells = m.facts.cells;
  const first = lines.length + 2;
  lines.push("");
  let r = first;
  while (cells + 12 <= 100000) {
    const i = r - first;
    lines.push([String(i + 1), String(46000 + (i % 365)), REGIONS[i % 6], "P" + (i % 500), String(1 + ((i * 7) % 50)), String(5 + ((i * 13) % 997) / 10),
      String(i % 977), String(i % 313), String((i % 20) / 100), CHANNELS[i % 4], String(1 + (i % 97) / 10), String(i % 1000)].join(","));
    cells += 12; r++;
  }
  return { csv: lines.join("\n") + "\n", facts: { ...m.facts, cells, read: "A1:BP" + (r - 1) } };
}

export function generate(shape, size) {
  switch (shape) {
    case "caps": return caps();
    case "table": return table(size, true);
    case "values": return table(size, false);
    case "model": return model(size);
    case "lookup": return lookup(size);
  }
  throw new Error("unknown shape " + shape);
}
