// M13 history families (docs/contracts/m13.md §3). Every history is a pure function of (seed, family,
// index): it never reads the engine, so a seed gives the same bytes on every host, and
// tests/m13/histories.lock pins the blocking set. A history is setup transactions plus edit
// transactions; every transaction is compared, setup included.
//   {op:"apply2", entries:[...], unbounded?, diffLimit?}   cell entries {ref,input}, structural {op,...}
//   {op:"import", ref, csv, diffLimit?}                    an importCsv (journal row version 3)
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "../..");

/** xoshiro128** seeded from SHA-256 of the parts: the same stream in Node, Bun and on every platform. */
export class Rng {
  constructor(...parts) {
    const h = createHash("sha256").update(parts.join("\u0000")).digest();
    this.s = [0, 4, 8, 12].map((i) => h.readUInt32LE(i));
    if (this.s.every((x) => x === 0)) this.s[0] = 1;
  }
  next() {
    const s = this.s;
    const rotl = (x, k) => ((x << k) | (x >>> (32 - k))) >>> 0;
    const result = Math.imul(rotl(Math.imul(s[1], 5) >>> 0, 7), 9) >>> 0;
    const t = (s[1] << 9) >>> 0;
    s[2] ^= s[0]; s[3] ^= s[1]; s[1] ^= s[2]; s[0] ^= s[3]; s[2] ^= t; s[3] = rotl(s[3] >>> 0, 11);
    for (let i = 0; i < 4; i++) s[i] >>>= 0;
    return result;
  }
  float() { return this.next() / 4294967296; }
  int(n) { return Math.floor(this.float() * n); }
  range(a, b) { return a + this.int(b - a + 1); }
  chance(p) { return this.float() < p; }
  pick(xs) { return xs[this.int(xs.length)]; }
  /** One value of [weight, value] pairs. */
  weighted(pairs) {
    const total = pairs.reduce((t, [w]) => t + w, 0);
    let u = this.float() * total;
    for (const [w, v] of pairs) if ((u -= w) < 0) return v;
    return pairs[pairs.length - 1][1];
  }
}

export function col(n) {
  let s = "";
  for (let c = n; c > 0; c = Math.floor((c - 1) / 26)) s = String.fromCharCode(65 + ((c - 1) % 26)) + s;
  return s;
}
const quote = (tab) => (/^[A-Za-z_][A-Za-z0-9_]*$/.test(tab) ? tab : "'" + tab.replace(/'/g, "''") + "'");
export const ref = (tab, row, c) => quote(tab) + "!" + col(c) + row;
const num = (r, lo, hi, places = 2) => String(Math.round((lo + r.float() * (hi - lo)) * 10 ** places) / 10 ** places);
const set = (tab, row, c, input) => ({ ref: ref(tab, row, c), input });

/** 80% one entry, 20% two to five (design §5.1), with a seeded diffLimit. */
function batch(r, one) {
  const n = r.chance(0.8) ? 1 : r.range(2, 5);
  const entries = [];
  for (let i = 0; i < n; i++) entries.push(...[one(r)].flat());
  return withLimit(r, { op: "apply2", entries });
}
/** diffLimit absent (70%), 0 (15%) or 10000 (15%): the Worker sends all three. */
function withLimit(r, tx) {
  const u = r.float();
  if (u < 0.15) tx.diffLimit = 0;
  else if (u < 0.3) tx.diffLimit = 10000;
  return tx;
}
function chunks(entries, size = 500) {
  const out = [];
  for (let i = 0; i < entries.length; i += size) out.push({ op: "apply2", entries: entries.slice(i, i + size) });
  return out;
}
const TEXT = ["North", "pending", "n/a", "x", "TOTAL", "'0042", "TRUE", "#N/A"];

// ---------------------------------------------------------------------------------------------
// 1. Locked fixtures (tests/fixtures; their names make most formulas 1x1 anchors), tamper sites
// ---------------------------------------------------------------------------------------------
export const FIXTURES = ["dcf", "budget-vs-actuals", "cap-table-waterfall", "freight-tariff", "inventory-ledger",
  "loan-amortization", "payroll-register", "pricing-calculator", "saas-cohort", "three-statement"];
const fixtureCache = new Map();
function fixture(stem) {
  if (!fixtureCache.has(stem)) fixtureCache.set(stem, JSON.parse(readFileSync(join(ROOT, "tests/fixtures", stem + ".json"), "utf8")));
  return fixtureCache.get(stem);
}

function fixtures(r, stem) {
  const d = fixture(stem);
  const tabs = Object.fromEntries(d.sheets);
  const tabOps = [];
  if (tabs[1] !== "Sheet1") tabOps.push({ op: "renameSheet", sheet: "Sheet1", name: tabs[1] });
  for (const [sid, name] of d.sheets) if (sid !== 1) tabOps.push({ op: "addSheet", name, id: sid });
  for (const [name, definition] of d.names) tabOps.push({ op: "defineName", name, scope: null, definition: "=" + definition });
  const setup = [{ op: "apply2", entries: tabOps }];
  const cells = d.cells.map(([s, row, c, raw]) => set(tabs[s], row, c, raw));
  // the DCF is entered the way an agent enters it (500-entry applies); the others in one unbounded write
  if (stem === "dcf") setup.push(...chunks(cells));
  else setup.push({ op: "apply2", entries: cells, unbounded: true, diffLimit: 0 });
  const formula = new Map(), inputs = [], formulas = [];
  for (const [s, row, c, raw] of d.cells) {
    if (raw.startsWith("=")) { formula.set(s + ":" + row + ":" + c, raw); formulas.push([s, row, c]); }
    else if (s === 3 && row >= 4 && /^-?[0-9.]+$/.test(raw)) inputs.push([s, row, c, +raw]);
  }
  const drivers = d.cells.filter(([s, row, c]) => s === 2 && c === 2 && row >= 4).map(([, row, , raw]) => [row, raw]);
  const sens = tabs[4];
  const overwritten = [];
  const tamperAt = new Set([r.range(0, 3), r.range(4, 7), r.range(8, 10)]);
  let scc = false;
  const step = (r, k) => {
    if (tamperAt.has(k)) {
      // tests/fixtures/README.md "Repeatable tamper sites": one additional multi-edit transaction
      const kind = r.pick(["vertical", "horizontal", "orphan", "scc"]);
      if (kind === "vertical") return { op: "apply2", entries: [set(tabs[3], 24, 6, num(r, 1000, 900000, 0))] };
      if (kind === "horizontal") return { op: "apply2", entries: [set(tabs[4], 4, 7, num(r, 0, 1e6, 2))] };
      if (kind === "orphan") return { op: "apply2", entries: [set(tabs[3], 1004, 2, num(r, 1, 1e6, 0))] };
      scc = true;
      return { op: "apply2", entries: [set(tabs[1], 10, 8, "=I10"), set(tabs[1], 10, 9, "=H10")] };
    }
    if (scc && r.chance(0.4)) {
      scc = false;
      return { op: "apply2", entries: [set(tabs[1], 10, 8, r.chance(0.5) ? "" : "7")] };
    }
    return batch(r, (r) => {
      const kind = r.weighted([[30, "driver"], [40, "detail"], [10, "typed"], [8, "restore"], [7, "clear"], [5, "text"]]);
      if (kind === "driver") {
        const [row, raw] = r.pick(drivers);
        let input;
        if (raw.includes("!")) input = sens + "!" + col(r.range(2, 13)) + r.range(4, 19);
        else if (/^[0-9]+$/.test(raw) && +raw < 20) input = String(r.range(0, 11));
        else input = String(Math.round(+raw * (0.7 + r.float() * 0.6) * 1e6) / 1e6);
        return set(tabs[2], row, 2, input);
      }
      if (kind === "restore" && overwritten.length) {
        const [s, row, c] = overwritten.splice(r.int(overwritten.length), 1)[0];
        return set(tabs[s], row, c, formula.get(s + ":" + row + ":" + c));
      }
      if (kind === "typed") {
        const [s, row, c] = r.pick(formulas);
        overwritten.push([s, row, c]);
        return set(tabs[s], row, c, r.chance(0.7) ? num(r, 0, 1e5, 2) : "=" + col(r.range(2, 5)) + r.range(4, 50) + "*2");
      }
      const [s, row, c, v] = r.pick(inputs);
      const input = kind === "text" ? r.pick(TEXT) : kind === "clear" ? "" : String(Math.round(v * (0.5 + r.float()) * 1e4) / 1e4);
      return set(tabs[s], row, c, input);
    });
  };
  return { label: stem, setup, step };
}

// ---------------------------------------------------------------------------------------------
// 2. Ledger with running totals
// ---------------------------------------------------------------------------------------------
function ledger(r) {
  const N = 120, T = "Sheet1", last = N + 1;
  const formulaAt = (c, row) => ({
    4: row === 2 ? "=C2" : "=D" + (row - 1) + "+C" + row,
    5: "=C" + row + "*$H$1",
    6: "=IF(C" + row + ">50,\"big\",\"small\")",
  })[c];
  const entries = ["id", "region", "amount", "running", "tax", "size"].map((h, i) => set(T, 1, i + 1, h));
  const regions = ["North", "South", "East", "West"];
  for (let row = 2; row <= last; row++) {
    entries.push(set(T, row, 1, String(row - 1)), set(T, row, 2, regions[row % 4]), set(T, row, 3, num(r, 1, 100)));
    for (const c of [4, 5, 6]) entries.push(set(T, row, c, formulaAt(c, row)));
  }
  ["0.2", "=SUM(C2:C" + last + ")", "=SUMIF(B2:B" + last + ",\"North\",C2:C" + last + ")", "=D" + last,
    "=COUNTIF(F2:F" + last + ",\"big\")", "=MAX(C:C)", "=AVERAGE(E2:E" + last + ")", "=H2-H4"].forEach((f, i) => entries.push(set(T, i + 1, 8, f)));
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[58, "amount"], [8, "rate"], [12, "region"], [14, "typed"], [8, "append"]]);
    const row = r.range(2, last);
    if (kind === "amount") return set(T, row, 3, r.chance(0.9) ? num(r, 1, 100) : r.pick(["", "abc", "=C2*2"]));
    if (kind === "rate") return set(T, 1, 8, num(r, 0, 0.5, 3));
    if (kind === "region") return set(T, row, 2, r.pick([...regions, "north", ""]));
    if (kind === "append") return set(T, r.range(last + 1, last + 20), r.pick([1, 3]), num(r, 1, 100));
    const c = r.pick([4, 5, 6]);
    return set(T, row, c, r.weighted([[45, formulaAt(c, row)], [35, num(r, 0, 500)], [10, ""], [10, "text"]]));
  });
  return { setup: chunks(entries), step };
}

// ---------------------------------------------------------------------------------------------
// 3, 4. SUMIFS / COUNTIFS report; INDEX/MATCH, XLOOKUP and VLOOKUP over tables; a named rate
// ---------------------------------------------------------------------------------------------
function report(r) {
  const R = "Sheet1", D = "Data", P = "Prices", N = 200, last = N + 1;
  const regions = ["North", "South", "East", "West"];
  const entries = [];
  for (let i = 1; i <= 20; i++) entries.push(set(P, i + 1, 1, "P" + i), set(P, i + 1, 2, num(r, 2, 90)), set(P, i + 1, 3, r.pick(["tools", "parts", "fuel"])));
  entries.push(set(P, 1, 5, "0.07"));
  for (let row = 2; row <= last; row++) {
    entries.push(set(D, row, 1, r.pick(regions)), set(D, row, 2, "P" + r.range(1, 20)), set(D, row, 3, String(r.range(1, 12))),
      set(D, row, 4, String(r.range(1, 40))),
      set(D, row, 5, "=INDEX(Prices!$B$2:$B$21,MATCH(B" + row + ",Prices!$A$2:$A$21,0))"),
      set(D, row, 6, "=D" + row + "*E" + row + "*(1+TaxRate)"),
      set(D, row, 7, "=XLOOKUP(B" + row + ",Prices!$A$2:$A$21,Prices!$C$2:$C$21,\"none\")"),
      set(D, row, 8, "=VLOOKUP(B" + row + ",Prices!$A$2:$B$21,2,FALSE)"));
  }
  const span = (c) => "Data!$" + c + "$2:$" + c + "$" + last;
  for (let m = 1; m <= 12; m++) entries.push(set(R, 1, m + 1, String(m)));
  regions.forEach((g, i) => {
    const row = i + 2;
    entries.push(set(R, row, 1, g));
    for (let m = 1; m <= 12; m++) entries.push(set(R, row, m + 1, "=SUMIFS(" + span("F") + "," + span("A") + ",$A" + row + "," + span("C") + "," + col(m + 1) + "$1)"));
    entries.push(set(R, row, 14, "=COUNTIFS(" + span("A") + ",$A" + row + "," + span("D") + ",\">\"&$P$1)"),
      set(R, row, 15, "=AVERAGEIFS(" + span("F") + "," + span("A") + ",$A" + row + ")"));
  });
  entries.push(set(R, 1, 16, "20"), set(R, 1, 17, "P7"), set(R, 2, 17, "=XLOOKUP(Q1,Prices!A2:A21,Prices!B2:B21,0)"),
    set(R, 3, 17, "=MATCH(Q1,Prices!A2:A21,0)"), set(R, 4, 17, "=SUMPRODUCT((" + span("A") + "=\"North\")*" + span("F") + ")"));
  const setup = [{ op: "apply2", entries: [{ op: "addSheet", name: D }, { op: "addSheet", name: P },
    { op: "defineName", name: "TaxRate", scope: null, definition: "=Prices!$E$1" }] }, ...chunks(entries)];
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[45, "qty"], [10, "region"], [10, "product"], [10, "price"], [5, "rename"], [5, "threshold"], [5, "lookup"], [5, "tax"], [5, "typed"]]);
    const row = r.range(2, last);
    if (kind === "qty") return set(D, row, 4, r.chance(0.92) ? String(r.range(0, 60)) : "");
    if (kind === "region") return set(D, row, 1, r.pick([...regions, "Central"]));
    if (kind === "product") return set(D, row, 2, "P" + r.range(1, 22));
    if (kind === "price") return set(P, r.range(2, 21), 2, num(r, 2, 90));
    if (kind === "rename") return set(P, r.range(2, 21), 1, "P" + r.range(1, 24));
    if (kind === "threshold") return set(R, 1, 16, String(r.range(0, 40)));
    if (kind === "lookup") return set(R, 1, 17, "P" + r.range(1, 22));
    if (kind === "tax") return set(P, 1, 5, num(r, 0, 0.25, 3));
    return r.chance(0.5) ? set(D, row, r.pick([5, 6, 7]), num(r, 0, 99)) : set(R, r.range(2, 5), r.range(2, 13), r.chance(0.5) ? "0" : "");
  });
  return { setup, step };
}

// ---------------------------------------------------------------------------------------------
// 5. INDIRECT, OFFSET, computed range endpoints, and names (one of them dynamic)
// ---------------------------------------------------------------------------------------------
function dynrefs(r) {
  const T = "Inputs", O = "Other";
  const entries = [];
  for (let row = 1; row <= 60; row++) entries.push(set(T, row, 1, num(r, 0, 100)), set(T, row, 2, num(r, 0, 100)), set(O, row, 1, num(r, 0, 100)));
  ["7", "2", "4", "30", "A", "Inputs", "1.5"].forEach((v, i) => entries.push(set(T, i + 1, 11, v)));
  const M = ["=INDIRECT(K5&K1)", "=SUM(INDIRECT(K5&\"1:\"&K5&K4))", "=SUM(OFFSET(A1,K2,0,K3,1))", "=SUM(A1:INDEX(A:A,K4))",
    "=INDIRECT(\"'\"&K6&\"'!A\"&K1)", "=SUM(OFFSET(B1,0,0,K4,1))*2", "=M3+M4", "=AVERAGE(INDEX(A1:B60,0,IF(K5=\"A\",1,2)))",
    "=SUM(Window)", "=Rate*K1", "=COUNT(OFFSET(A1,0,0,K4,2))", "=SUM(A1:A60)"];
  M.forEach((f, i) => entries.push(set(T, i + 1, 13, f)));
  for (let row = 1; row <= 6; row++) entries.push(set(T, row, 16, "=M" + row + "/2+B" + row));
  for (let row = 1; row <= 60; row++) entries.push(set(T, row, 20, "=A" + row + "*2"), set(T, row, 21, "=T" + row + "+B" + row), set(T, row, 22, "=U" + row + "/3"));
  const setup = [{ op: "apply2", entries: [{ op: "renameSheet", sheet: "Sheet1", name: T }, { op: "addSheet", name: O },
    { op: "defineName", name: "Window", scope: null, definition: "=OFFSET(Inputs!$A$1,0,0,Inputs!$K$3,1)" },
    { op: "defineName", name: "Rate", scope: null, definition: "=Inputs!$K$7" }] }, { op: "apply2", entries }];
  const step = (r) => {
    if (r.chance(0.06)) {
      return withLimit(r, { op: "apply2", entries: [r.chance(0.5)
        ? { op: "defineName", name: "Window", scope: null, definition: "=OFFSET(Inputs!$" + r.pick(["A", "B"]) + "$1,0,0,Inputs!$K$" + r.pick([3, 4]) + ",1)" }
        : { op: "defineName", name: "Rate", scope: null, definition: "=Inputs!$K$" + r.pick([7, 8]) }] });
    }
    return batch(r, (r) => {
      const kind = r.weighted([[35, "data"], [10, "other"], [32, "control"], [8, "typed"], [8, "derived"], [7, "k8"]]);
      if (kind === "data") return set(T, r.range(1, 60), r.range(1, 2), r.chance(0.93) ? num(r, 0, 100) : "");
      if (kind === "other") return set(O, r.range(1, 60), 1, num(r, 0, 100));
      if (kind === "k8") return set(T, 8, 11, num(r, 0, 5));
      if (kind === "control") {
        const k = r.range(1, 7);
        const v = [() => String(r.range(1, 60)), () => String(r.range(0, 10)), () => String(r.range(1, 10)), () => String(r.range(5, 60)),
          () => r.pick(["A", "B"]), () => r.pick(["Inputs", "Other"]), () => num(r, 0, 3)][k - 1]();
        return set(T, k, 11, v);
      }
      if (kind === "typed") { const row = r.range(1, 12); return set(T, row, 13, r.chance(0.6) ? num(r, 0, 10) : M[row - 1]); }
      return set(T, r.range(1, 12), 17, r.pick(["=M" + r.range(1, 12) + "*3", "=SUM(OFFSET(A1,0,0," + r.range(1, 9) + ",1))", "=INDIRECT(\"B\"&" + r.range(1, 60) + ")"]));
    });
  };
  return { setup, step };
}

// ---------------------------------------------------------------------------------------------
// 6a. Dynamic arrays without anchor-anchor collisions: each anchor owns its columns. Reshapes,
//     value blocks (#SPILL!) and unblocks, # readers, 1x1 anchors
// ---------------------------------------------------------------------------------------------
function spills(r) {
  const T = "Sheet1";
  const entries = [];
  for (let row = 2; row <= 41; row++) entries.push(set(T, row, 1, String(r.range(1, 30))), set(T, row, 2, r.pick(["x", "y", "z"])));
  entries.push(set(T, 1, 26, "3"), set(T, 2, 26, "4"));
  const anchors = [[2, 4, "=SEQUENCE(Z1)"], [2, 5, "=FILTER(A2:A41,B2:B41=\"x\")"], [2, 6, "=SORT(A2:A21)"], [2, 7, "=UNIQUE(B2:B41)"],
    [2, 8, "=E2#*2"], [2, 9, "=SUM(E2#)"], [2, 10, "=COUNT(D2#)"], [20, 12, "=SEQUENCE(1,Z2)"], [30, 12, "=TRANSPOSE(SEQUENCE(Z2))"],
    [2, 19, "=SORTBY(A2:A11,B2:B11)"], [2, 20, "=SUM(SEQUENCE(Z1))"], [3, 21, "=INDEX(SORT(A2:A41),1)"], [2, 22, "=G2#"],
    [44, 4, "=SEQUENCE(Z1,1,10,2)"]];
  for (const [row, c, f] of anchors) entries.push(set(T, row, c, f));
  const blocked = [];
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[34, "data"], [10, "cat"], [20, "shape"], [6, "block"], [18, "unblock"], [7, "retype"], [5, "clear"]]);
    if (kind === "data") return set(T, r.range(2, 41), 1, r.chance(0.92) ? String(r.range(1, 30)) : "");
    if (kind === "cat") return set(T, r.range(2, 41), 2, r.pick(["x", "y", "z", "w"]));
    if (kind === "shape") return set(T, r.range(1, 2), 26, String(r.range(1, r.chance(0.5) ? 6 : 8)));
    if (kind === "block") {
      const at = r.chance(0.7) ? [r.range(3, 14), r.pick([4, 5, 6, 7, 8])] : [20, r.range(13, 17)];
      blocked.push(at);
      return set(T, at[0], at[1], r.chance(0.7) ? num(r, 0, 9) : "block");
    }
    if (kind === "unblock" && blocked.length) {
      const [row, c] = blocked.splice(r.int(blocked.length), 1)[0];
      return set(T, row, c, "");
    }
    const [row, c, f] = r.pick(anchors);
    return set(T, row, c, kind === "clear" ? "" : f);
  });
  return { setup: [{ op: "apply2", entries }], step };
}

// ---------------------------------------------------------------------------------------------
// 6b. Dynamic arrays that collide (D1's class): anchors of variable shape in one small area
// ---------------------------------------------------------------------------------------------
function collisions() {
  const T = "Sheet1";
  const shapes = ["=SEQUENCE(1,$A$1)", "=SEQUENCE($A$1)", "=SEQUENCE($B$1,2)", "=SEQUENCE(2,$B$1)", "=TRANSPOSE(SEQUENCE($A$1))"];
  const entries = [set(T, 1, 1, "2"), set(T, 1, 2, "2"), set(T, 3, 1, shapes[0]), set(T, 1, 3, shapes[1]), set(T, 10, 1, "=SUM(C1#)")];
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[35, "size"], [30, "anchor"], [15, "clear"], [10, "reader"], [10, "value"]]);
    if (kind === "size") return set(T, 1, r.range(1, 2), String(r.range(1, 4)));
    const row = r.range(2, 7), c = r.range(1, 6);
    if (kind === "anchor") return set(T, row, c, r.pick(shapes));
    if (kind === "clear") return set(T, row, c, "");
    if (kind === "value") return set(T, row, c, String(r.range(0, 9)));
    return set(T, r.range(10, 12), r.range(1, 3), "=SUM(" + col(c) + row + "#)");
  });
  return { setup: [{ op: "apply2", entries }], step };
}

// ---------------------------------------------------------------------------------------------
// 7. Volatile: RAND, RANDBETWEEN, RANDARRAY, NOW, TODAY and their readers
// ---------------------------------------------------------------------------------------------
function volatile(r) {
  const T = "Sheet1";
  const base = [[1, 1, "=RAND()"], [2, 1, "=RANDBETWEEN(1,100)"], [3, 1, "=NOW()"], [4, 1, "=TODAY()"], [5, 1, "=A1*100"],
    [6, 1, "=IF(A1>0.5,\"hi\",\"lo\")"], [1, 2, "=RANDARRAY(4)"], [1, 3, "=SUM(B1#)"], [1, 4, "=YEAR(A4)"], [7, 1, "=A3-A4"]];
  const entries = base.map(([row, c, f]) => set(T, row, c, f));
  for (let row = 1; row <= 30; row++) entries.push(set(T, row, 5, num(r, 0, 50)), set(T, row, 6, "=E" + row + "*2+$A$2"));
  entries.push(set(T, 1, 7, "=SUM(F1:F30)"), set(T, 1, 8, "=E1+E2"), set(T, 2, 8, "=SUM(E1:E30)"));
  for (let row = 1; row <= 60; row++) entries.push(set(T, row, 14, num(r, 0, 9)), set(T, row, 15, "=N" + row + "*3+E1"), set(T, row, 16, "=O" + row + "-N" + row));
  const extra = ["=RAND()+E3", "=NOW()-A3", "=RANDBETWEEN(1,6)*H1", "=TODAY()+E1", "=SUM(RANDARRAY(3))", "=IF(RAND()<0.5,E4,E5)"];
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[35, "input"], [20, "block"], [12, "add"], [8, "clear"], [10, "typed"], [15, "plain"]]);
    if (kind === "input") return set(T, r.range(1, 30), 5, num(r, 0, 50));
    if (kind === "block") return set(T, r.range(1, 60), 14, num(r, 0, 9));
    if (kind === "add") return r.chance(0.2) ? set(T, 1, 12, "=RANDARRAY(2,2)") : set(T, r.range(1, 10), 10, r.pick(extra));
    if (kind === "clear") return r.chance(0.5) ? set(T, r.range(1, 10), 10, "") : set(T, 1, 12, "");
    if (kind === "typed") { const [row, c, f] = r.pick(base); return set(T, row, c, r.chance(0.5) ? num(r, 0, 1, 3) : f); }
    return set(T, r.range(1, 2), 8, r.pick(["=E1+E2", "=SUM(E1:E30)", "=MAX(E1:E30)", "7"]));
  });
  return { setup: [{ op: "apply2", entries }], step };
}

// ---------------------------------------------------------------------------------------------
// 8. Cycles: create, extend and break them, on one sheet and across two
// ---------------------------------------------------------------------------------------------
function cycles(r) {
  const T = "Sheet1", O = "Other";
  const entries = [set(T, 1, 1, "1")];
  for (let row = 2; row <= 20; row++) entries.push(set(T, row, 1, "=A" + (row - 1) + "+1"));
  entries.push(set(T, 1, 2, "=SUM(A1:A20)"), set(T, 1, 3, "=A20*2"), set(O, 1, 1, "=Sheet1!A10*2"), set(O, 2, 1, "=A1+Sheet1!B1"));
  for (let row = 1; row <= 10; row++) entries.push(set(T, row, 7, num(r, 0, 10)), set(T, row, 8, "=G" + row + "*3"));
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[30, "plain"], [20, "create"], [12, "extend"], [20, "break"], [8, "self"], [10, "cross"]]);
    if (kind === "plain") return r.chance(0.5) ? set(T, r.range(1, 10), 7, num(r, 0, 10)) : set(T, r.range(2, 20), 1, "=A" + r.range(1, 19) + "+1");
    if (kind === "create") return set(T, 1, 1, "=A" + r.range(2, 20) + "+1");
    if (kind === "extend") { const row = r.range(2, 20); return set(T, row, 1, "=A" + (row - 1) + "+A" + r.range(1, 20)); }
    if (kind === "break") return r.chance(0.6) ? set(T, 1, 1, String(r.range(0, 5))) : set(T, r.range(1, 3), r.pick([4, 5]), "");
    if (kind === "self") return set(T, r.range(1, 3), 4, r.pick(["=D1", "=D1+D2", "=SUM(D1:D3)", "=IF(G1>5,D2,0)"]));
    return r.chance(0.5) ? [set(T, 1, 5, "=Other!B1"), set(O, 1, 2, "=Sheet1!E1+1")] : set(O, 1, 2, r.pick(["", "4", "=A2"]));
  });
  return { setup: [{ op: "apply2", entries: [{ op: "addSheet", name: O }] }, { op: "apply2", entries }], step };
}

// ---------------------------------------------------------------------------------------------
// 9. Mixed batches with structural ops, names, formats and the time zone
// ---------------------------------------------------------------------------------------------
function structural(r) {
  const T = "Sheet1";
  const entries = [];
  for (let row = 2; row <= 41; row++) entries.push(set(T, row, 1, num(r, 0, 100)), set(T, row, 2, "=A" + row + "*2"), set(T, row, 3, "=SUM($A$2:A" + row + ")"));
  entries.push(set(T, 1, 4, "=SUM(A:A)"), set(T, 1, 5, "=Rate*D1"), set(T, 1, 6, "0.5"), set(T, 2, 6, "0.25"), set(T, 1, 7, "=NOW()"));
  entries.push(set("Calc", 1, 1, "=Sheet1!D1+Sheet1!B5"), set("Calc", 2, 1, "=SUM(Sheet1!B2:B41)"), set("Calc", 3, 1, "=INDIRECT(\"Sheet1!A\"&B3)"),
    set("Calc", 3, 2, "5"), set("Calc", 4, 1, "=SHEETS()"));
  const setup = [{ op: "apply2", entries: [{ op: "addSheet", name: "Calc" }, { op: "defineName", name: "Rate", scope: null, definition: "=Sheet1!$F$1" }] },
    { op: "apply2", entries }];
  let calcName = "Calc", tabs = 0;
  const step = (r) => {
    const out = [];
    const kind = r.weighted([[40, "cells"], [12, "rows"], [10, "cols"], [8, "sheet"], [8, "rename"], [8, "name"], [8, "format"], [3, "zone"], [3, "move"]]);
    const at = r.range(2, 40);
    if (kind === "rows") out.push({ op: r.chance(0.55) ? "insertRows" : "deleteRows", ref: T + "!" + at + ":" + (at + r.int(3)) });
    if (kind === "cols") { const c = r.range(2, 11); out.push({ op: r.chance(0.5) ? "insertColumns" : "deleteColumns", ref: T + "!" + col(c) + ":" + col(c + r.int(2)) }); }
    if (kind === "sheet") out.push(r.chance(0.6) || !tabs ? { op: "addSheet", name: "Tab" + (++tabs) } : { op: "deleteSheet", sheet: "Tab" + tabs-- });
    if (kind === "rename") { const next = calcName === "Calc" ? "Calc Two" : "Calc"; out.push({ op: "renameSheet", sheet: calcName, name: next }); calcName = next; }
    if (kind === "name") out.push(r.chance(0.7) ? { op: "defineName", name: "Rate", scope: null, definition: "=Sheet1!$F$" + r.range(1, 2) }
      : { op: "defineName", name: "Spare" + r.range(1, 3), scope: null, definition: "=Sheet1!$A$" + r.range(2, 9) });
    if (kind === "format") out.push({ op: "setFormat", ref: T + "!A" + at + ":C" + (at + r.int(4)), format: r.pick(["0.00%", "General", "#,##0.00", "yyyy-mm-dd"]) });
    if (kind === "zone") out.push({ op: "setTimeZone", timeZone: r.pick(["UTC", "America/Chicago", "Asia/Tokyo"]) });
    if (kind === "move") out.push({ op: "moveSheet", sheet: calcName, index: r.range(0, 1) });
    const n = kind === "cells" ? r.range(1, 3) : r.int(3);
    for (let i = 0; i < n; i++) {
      const row = r.range(1, 45);
      out.push(r.chance(0.7) ? set(T, row, 1, num(r, 0, 100)) : set(T, row, r.range(2, 3), r.pick(["=A" + row + "*3", "", "=SUM(A1:A" + row + ")"])));
    }
    return withLimit(r, { op: "apply2", entries: out });
  };
  return { setup, step };
}

// ---------------------------------------------------------------------------------------------
// Whole columns and rows (M9b): SUM(A:A), SUMIFS(C:C,B:B,..), whole-column arithmetic
// ---------------------------------------------------------------------------------------------
function wholecol(r) {
  const T = "Sheet1";
  const entries = [];
  for (let row = 1; row <= 60; row++) entries.push(set(T, row, 1, num(r, 0, 100)), set(T, row, 2, r.pick(["x", "y", "z"])), set(T, row, 3, num(r, 0, 10)));
  const F = ["=SUM(A:A)", "=SUMIFS(C:C,B:B,\"x\")", "=COUNTA(B:B)", "=MAX(A:A)", "=AVERAGEIF(B:B,\"y\",A:A)", "=XLOOKUP(G1,A:A,C:C,\"none\")",
    "=MATCH(G1,A:A,0)", "=SUMPRODUCT((B1:B60=\"x\")*A1:A60)", "=SUM(A:A*2)", "=COUNTIF(A:A,\">\"&G2)", "=SUM(70:70)", "=SUM(C:C)-SUM(C1:C60)"];
  F.forEach((f, i) => entries.push(set(T, i + 1, 5, f)));
  entries.push(set(T, 1, 7, "50"), set(T, 2, 7, "40"));
  const step = (r) => batch(r, (r) => {
    const kind = r.weighted([[40, "a"], [10, "b"], [10, "c"], [12, "far"], [10, "control"], [8, "row70"], [10, "typed"]]);
    if (kind === "a") return set(T, r.range(1, 60), 1, r.chance(0.9) ? num(r, 0, 100) : "");
    if (kind === "b") return set(T, r.range(1, 60), 2, r.pick(["x", "y", "z", ""]));
    if (kind === "c") return set(T, r.range(1, 60), 3, num(r, 0, 10));
    if (kind === "far") return set(T, r.range(61, 400), r.range(1, 3), r.chance(0.8) ? num(r, 0, 100) : "");
    if (kind === "control") return set(T, r.range(1, 2), 7, num(r, 0, 100, 0));
    if (kind === "row70") return set(T, 70, r.range(1, 8), num(r, 0, 9));
    const i = r.int(F.length);
    return set(T, i + 1, 5, r.chance(0.5) ? num(r, 0, 9) : F[i]);
  });
  return { setup: [{ op: "apply2", entries }], step };
}

// ---------------------------------------------------------------------------------------------
// Generated shapes (CHIS-176 model, table and lookup, scaled down) imported as CSV, then edited,
// with volatile and computed references typed in and further importCsv writes
// ---------------------------------------------------------------------------------------------
const csvField = (f) => (/[",\n]/.test(f) ? '"' + f.replace(/"/g, '""') + '"' : f);
function shape(kind, r) {
  const rows = [];
  if (kind === "model") {
    const lines = 24, month = (m) => col(3 + m);
    rows.push(["Scenario", "1", "Inflation", "0.02"]);
    rows.push(["Line", "Start", "Rate", ...Array.from({ length: 12 }, (_, m) => "M" + (m + 1)), "Y1"]);
    const inputs = [[1, 2], [1, 4]];
    for (let i = 0; i < lines; i++) {
      const row = i + 3, k = i % 6, f = ["Line " + (i + 1)];
      if (k === 5) { f.push("=SUM(B" + (row - 5) + ":B" + (row - 1) + ")", ""); for (let m = 1; m <= 12; m++) f.push("=SUM(" + month(m) + (row - 5) + ":" + month(m) + (row - 1) + ")"); }
      else if (k < 3) { f.push(String(1000 + r.int(9000)), num(r, 0.001, 0.02, 3), "=$B" + row + "*$B$1"); for (let m = 2; m <= 12; m++) f.push("=" + month(m - 1) + row + "*(1+$C" + row + ")"); inputs.push([row, 2], [row, 3]); }
      else { f.push("", num(r, 0.3, 0.6, 2)); for (let m = 1; m <= 12; m++) f.push("=" + month(m) + (row - 3) + "*$C" + row + "*(1+$D$1)"); inputs.push([row, 3]); }
      f.push("=SUM(D" + row + ":O" + row + ")");
      rows.push(f);
    }
    return { rows, inputs };
  }
  if (kind === "table") {
    const n = 150;
    rows.push(["id", "region", "qty", "price", "amount", "", "total", "=SUM(E2:E" + (n + 1) + ")"]);
    for (let i = 0; i < n; i++) rows.push([String(i + 1), r.pick(["North", "South", "East"]), String(r.range(1, 50)), num(r, 1, 99), "=C" + (i + 2) + "*D" + (i + 2)]);
    rows[2].push("", "north", "=SUMIF(B2:B" + (n + 1) + ",\"North\",E2:E" + (n + 1) + ")");
    return { rows, inputs: Array.from({ length: n }, (_, i) => [i + 2, 3 + (i % 2)]) };
  }
  const lanes = 30, n = 120;
  rows.push(["lane", "rate", "fuel", "", "shipment", "lane", "month", "tonnes", "rate", "fuel", "cost", "", "lane", ...Array.from({ length: 6 }, (_, m) => "m" + (m + 1))]);
  for (let row = 2; row <= Math.max(n, lanes) + 1; row++) {
    const f = row <= lanes + 1 ? ["L" + (row - 1), num(r, 80, 200, 0), num(r, 0.08, 0.13, 2), ""] : ["", "", "", ""];
    if (row <= n + 1) f.push("S" + (row - 1), "L" + r.range(1, lanes), String(r.range(1, 6)), num(r, 1, 40, 1),
      "=INDEX($B$2:$B$" + (lanes + 1) + ",MATCH(F" + row + ",$A$2:$A$" + (lanes + 1) + ",0))",
      "=INDEX($C$2:$C$" + (lanes + 1) + ",MATCH(F" + row + ",$A$2:$A$" + (lanes + 1) + ",0))", "=H" + row + "*I" + row + "*(1+J" + row + ")");
    else f.push("", "", "", "", "", "", "");
    if (row <= lanes + 1) { f.push("", "=A" + row); for (let m = 1; m <= 6; m++) f.push("=SUMIFS($K$2:$K$" + (n + 1) + ",$F$2:$F$" + (n + 1) + ",$M" + row + ",$G$2:$G$" + (n + 1) + "," + m + ")"); }
    rows.push(f);
  }
  return { rows, inputs: [...Array.from({ length: n }, (_, i) => [i + 2, 8]), ...Array.from({ length: lanes }, (_, i) => [i + 2, 2])] };
}
function generated(r, index) {
  const kind = ["model", "table", "lookup"][index % 3];
  const { rows, inputs } = shape(kind, r);
  const csv = rows.map((f) => { while (f.length && f[f.length - 1] === "") f.pop(); return f.map(csvField).join(","); }).join("\n") + "\n";
  const T = "Sheet1", spare = 40;
  const volatile = (r) => r.pick(["=RAND()*" + ref(T, ...r.pick(inputs)), "=NOW()", "=OFFSET(A1," + r.range(1, 20) + "," + r.range(1, 4) + ")",
    "=INDIRECT(\"B\"&" + r.range(2, 20) + ")*2", "=SUM(OFFSET(B2,0,0," + r.range(1, 9) + ",1))", "=RANDBETWEEN(1,9)+" + ref(T, ...r.pick(inputs))]);
  const step = (r) => {
    if (r.chance(0.05)) {
      const block = Array.from({ length: r.range(1, 4) }, () => [num(r, 0, 99), "=A1+" + r.range(1, 9)].join(",")).join("\n") + "\n";
      return withLimit(r, { op: "import", ref: T + "!" + col(spare + 3) + r.range(1, 30), csv: block });
    }
    return batch(r, (r) => {
      const kind = r.weighted([[60, "leaf"], [10, "driver"], [14, "volatile"], [8, "typed"], [8, "clear"]]);
      if (kind === "leaf") { const [row, c] = r.pick(inputs); return set(T, row, c, num(r, 0, 200)); }
      if (kind === "driver") return set(T, 1, 2, num(r, 0.5, 1.5));
      if (kind === "volatile") return set(T, r.range(1, 30), spare, volatile(r));
      if (kind === "clear") return set(T, r.range(1, 30), spare, "");
      return set(T, r.range(2, 20), r.range(5, 9), num(r, 0, 99));
    });
  };
  return { label: kind, setup: [{ op: "import", ref: T + "!A1", csv }], step };
}

// ---------------------------------------------------------------------------------------------
// Literal histories: D1 (CHIS-176 §0), its sheet-order control, the held-cells case (design §8) and
// the leftover-#CIRC! known defect (CHIS-201) with its two controls, the kept limit counts (DAV-25 PR 3)
// and the digest's block edges (DAV-25 PR 7)
// ---------------------------------------------------------------------------------------------
const one = (cell, input) => ({ op: "apply2", entries: [{ ref: "Sheet1!" + cell, input }] });
const many = (...pairs) => ({ op: "apply2", entries: pairs.map(([cell, input]) => ({ ref: "Sheet1!" + cell, input })) });
const LEFTOVER = '=IF(A1=1,SEQUENCE(2,2),IF(AND(C2="",C3=""),IF(ISERROR(C1),5,6),7))';
export const LITERAL = {
  "d1": [one("A1", "2"), one("A3", "=SEQUENCE(1,A1)"), one("C1", "=SEQUENCE(A1)"), one("A1", "3")],
  "d1-sheet-order": [one("A1", "2"), one("C1", "=SEQUENCE(A1)"), one("A3", "=SEQUENCE(1,A1)"), one("A1", "3")],
  // design §8: a spill grows into cells another spill already holds. The holder (A3) is later in
  // sheet order than the grower (C1), so a replay that settles once at the end could disagree.
  "held-cells": [one("A1", "2"), one("A3", "=SEQUENCE(1,3)"), one("C1", "=SEQUENCE(A1)"), one("A1", "3"), one("E1", "=SUM(C1#)"),
    one("A1", "1"), one("A1", "4"), one("A3", ""), one("A1", "3")],
  "held-cells-early": [one("A1", "2"), one("C1", "=SEQUENCE(4)"), one("A3", "=SEQUENCE(1,A1)"), one("A1", "3"), one("E1", "=SUM(C1#)"),
    one("A1", "1"), one("C1", ""), one("A1", "4")],
  // CHIS-201 regression (contract §3.3): B2's spill shrinks and frees C2:C3 in the batch that adds
  // C1's spill there. All three histories must give 7, regardless of earlier spill cells.
  "leftover-circ": [one("A1", "1"), one("B2", LEFTOVER), many(["A1", "0"], ["C1", "=SEQUENCE(3)"])],
  "leftover-circ-fresh": [many(["A1", "0"], ["B2", LEFTOVER], ["C1", "=SEQUENCE(3)"])],
  "leftover-circ-split": [one("A1", "1"), one("B2", LEFTOVER), one("A1", "0"), one("C1", "=SEQUENCE(3)")],
  // chiselkit-sheet#30 on the incremental path (CHIS-232): the CHIS-201 sheet with 24 unrelated cells,
  // so that writes take the partial pass. The batch that frees B2's spill cells for C1 falls back
  // (anchor-set) to the full pass, which relearns the anchor order after dropping the stale cells: B2
  // must be 7 and C1:C3 1, 2, 3, live and on every replay. Then partial passes: a leaf write, A1 = 0
  // again (B2 in the cone, reading C1's spill cells as stored), a reader of C1's spill and B2, and a
  // leaf write. (A1 = 1 back, where B2 and C1 contest C2:C3, is left out: a lazy rebuild from an
  // earlier checkpoint gives B2 the cells live gives C1, on main too; CHIS-232.)
  "leftover-circ-padded": [many(...Array.from({ length: 12 }, (_, i) => [["G" + (i + 1), String(i + 1)], ["H" + (i + 1), "=G" + (i + 1) + "+1"]]).flat()),
    one("A1", "1"), one("B2", LEFTOVER), many(["A1", "0"], ["C1", "=SEQUENCE(3)"]), one("G5", "50"), one("A1", "0"),
    one("D1", "=SUM(C1:C3)+B2"), one("G6", "7"), one("A1", "0")],
  // DAV-25 PR 3: the limit counts a write keeps must move when a spill changes shape outside the
  // written cells. C2:C3 share the anchor's format, so as spill cells they do not count as populated;
  // when A1 shrinks the spill they become formatted blanks, which do (M12 §7), and back again.
  "kept-counts": [one("A1", "3"), one("C1", "=SEQUENCE(A1)"), { op: "apply2", entries: [{ op: "setFormat", ref: "Sheet1!C1:C3", format: "0.00%" }] },
    one("A1", "1"), one("A1", "3"), one("B5", "7")],
  // DAV-25 PR 7: the v2 digest keeps a hash per block of 64 rows (1-64, 65-128, ...). Every other
  // family stays inside the first block or edits away from its edges, so this one writes on the
  // last row of a block, moves values and a spill across block edges, shifts rows across them,
  // empties a block, and makes non-shifting writes outside the cell path (a revertTo-style unbounded
  // cell write, a name) whose dependents sit in other blocks.
  "block-edges": [many(["A64", "1"], ["A65", "=A64*2"], ["B128", "=SUM(A1:A200)"], ["C63", "=SEQUENCE(A64+1)"], ["D129", "=A65+1"]),
    { op: "apply2", entries: [{ op: "defineName", name: "K", scope: null, definition: "=Sheet1!$A$1" }, { ref: "Sheet1!E1", input: "=K*10" }] },
    one("A64", "3"), one("A64", "1"), one("A128", "5"),
    { op: "apply2", entries: [{ op: "insertRows", ref: "Sheet1!60:60" }] },
    { op: "apply2", unbounded: true, entries: [{ ref: "Sheet1!A65", input: "2" }] },
    { op: "apply2", entries: [{ op: "defineName", name: "K", scope: null, definition: "=Sheet1!$A$65" }] },
    { op: "apply2", entries: [{ op: "deleteRows", ref: "Sheet1!1:1" }] },
    one("D129", "")],
  // DAV-25 PR 5: formulas that read a spill's cells and not its anchor. When the anchor's values change
  // and its area does not, the incremental path reaches them only through the spill's cells.
  "spill-readers": [many(...Array.from({ length: 12 }, (_, i) => [["G" + (i + 1), String(i + 1)], ["H" + (i + 1), "=G" + (i + 1) + "+1"]]).flat()),
    one("A1", "2"), one("C1", "=SEQUENCE(3,1,A1)"), one("E2", "=C2*10"), one("E3", "=C3+C2"), one("A1", "5"),
    one("C1", "=SEQUENCE(3,1,A1,2)"), one("A1", "7")],
  // DAV-25 PR 5: writes on the full path between incremental ones, as a session whose writes ask for
  // different modes. The full-path writes rewire B1 from A1 to C1 and add D1; the incremental edits
  // after them must reach B1 and D1, so an index cannot outlive a write it did not see.
  "mode-switch": [many(...Array.from({ length: 12 }, (_, i) => [["G" + (i + 1), String(i + 1)], ["H" + (i + 1), "=G" + (i + 1) + "+1"]]).flat()),
    one("A1", "2"), one("B1", "=A1*2"), one("A1", "3"), { ...one("B1", "=C1*3"), recalc: "full" }, one("C1", "5"), one("A1", "4"),
    { ...one("D1", "=B1+1"), recalc: "full" }, one("C1", "6"), one("A1", "5")],
  // DAV-25 PR 5: an incremental edit grows C1's spill onto C4, so the partial pass falls back late and
  // C1 is #SPILL!; clearing C4 must then reach C1, which no index records as reading C4.
  "spill-unblock": [many(...Array.from({ length: 12 }, (_, i) => [["G" + (i + 1), String(i + 1)], ["H" + (i + 1), "=G" + (i + 1) + "+1"]]).flat()),
    one("A1", "2"), one("C1", "=SEQUENCE(A1)"), one("C4", "x"), one("A1", "4"), one("C4", ""), one("A1", "3"), one("C4", "y"), one("A1", "5")],
  // DAV-25 PR 5 on the v2 digest: C60's spill crosses the edge of the first 64-row block and nothing
  // else sits in the second, so when A1 changes its values on the partial pass only its spill cells
  // mark that block. Then B1 is rewritten to read D2, the spill of D1, a root anchor that runs after
  // it, so the partial pass must restart and fall back; A10 then reads D2 through INDIRECT, after D1.
  "partial-edges": [many(...Array.from({ length: 12 }, (_, i) => [["G" + (i + 1), String(i + 1)], ["H" + (i + 1), "=G" + (i + 1) + "+1"]]).flat()),
    one("A1", "2"), one("C60", "=SEQUENCE(10,1,A1)"), one("A1", "5"),
    many(["X1", "1"], ["X2", "X1"], ["B1", "=SEQUENCE(1)*X1"], ["D1", "=SEQUENCE(3)*X1"], ["A10", "=SEQUENCE(2)*INDIRECT(X2)"]),
    many(["B1", "=SEQUENCE(1)*X1+D2"], ["X1", "2"]), many(["X2", "D2"], ["X1", "3"]), one("A1", "7")],
};

/** Family name -> generator, blocking history count and edits per history, design §5.1 families covered. */
export const FAMILIES = {
  "fixture-dcf": { make: (r) => fixtures(r, "dcf"), histories: 1, edits: 40, design: [1, 10] },
  fixtures: { make: (r, i) => fixtures(r, FIXTURES[1 + (i % 9)]), histories: 9, edits: 12, design: [1, 10] },
  ledger: { make: ledger, histories: 3, edits: 60, design: [2, 10] },
  report: { make: report, histories: 3, edits: 40, design: [3, 4] },
  dynrefs: { make: dynrefs, histories: 3, edits: 60, design: [5] },
  spills: { make: spills, histories: 4, edits: 60, design: [6] },
  collisions: { make: collisions, histories: 4, edits: 40, design: [6] },
  volatile: { make: volatile, histories: 3, edits: 50, design: [7] },
  cycles: { make: cycles, histories: 3, edits: 50, design: [8] },
  structural: { make: structural, histories: 3, edits: 40, design: [9] },
  wholecol: { make: wholecol, histories: 3, edits: 50, design: ["whole columns"] },
  generated: { make: generated, histories: 3, edits: 50, design: ["generated shapes", 7] },
};

const CLOCK = 1767225600000; // 2026-01-01T00:00:00Z

/** History `index` of `family` for `seed`: {id, family, setup, txs:[{...tx, clock_ms, seed}]}. */
export function history(seed, family, index, scale = 1) {
  const txs = [];
  const stamp = (r, tx) => ({ ...tx, clock_ms: String(CLOCK + 1000 * (txs.length + 1)), seed: String(r.range(1, 2 ** 31)) });
  if (family === "literal") {
    const name = Object.keys(LITERAL)[index];
    const r = new Rng("m13", "literal", name);
    for (const tx of LITERAL[name]) txs.push(stamp(r, tx));
    return { id: name, family: name, setup: 0, txs };
  }
  const spec = FAMILIES[family];
  const r = new Rng("m13", String(seed), family, String(index));
  const made = spec.make(r, index);
  for (const tx of made.setup) txs.push(stamp(r, tx));
  const setup = txs.length;
  for (let k = 0; k < spec.edits * (family.startsWith("fixture") ? 1 : scale); k++) txs.push(stamp(r, made.step(r, k)));
  return { id: family + "/" + index + (made.label ? "-" + made.label : ""), family, setup, txs };
}

/** Every history of a run as [family, index]: the literal ones, then each family's histories x scale. */
export function plan({ scale = 1, only } = {}) {
  const out = [];
  const want = (name) => !only || only.includes(name);
  Object.keys(LITERAL).forEach((name, i) => { if (want("literal") || want(name)) out.push(["literal", i]); });
  for (const [family, spec] of Object.entries(FAMILIES)) {
    if (!want(family)) continue;
    const n = family.startsWith("fixture") ? spec.histories : spec.histories * scale;
    for (let i = 0; i < n; i++) out.push([family, i]);
  }
  return out;
}
