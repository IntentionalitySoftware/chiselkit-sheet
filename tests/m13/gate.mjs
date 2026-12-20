// M13 equivalence and replay gate (docs/contracts/m13.md). For every committed history it drives two
// engine configurations, the reference (full recalculation) and the candidate (the incremental path
// when the engine has one), through the same transactions and requires after every transaction:
//   live:   the whole reply bytes (diff, delta, ChangeSet, previous, counts, after) and the digest equal;
//   stream: a strict replay of the journal so far (the Worker's replay op) gives the same digest;
// and at the history's cold points (design §5.2), each rebuild gives the live candidate's digest,
// tabs and names, limit counts and read grid (values, formulas, display, formats, spills):
//   cold-strict (restore with every delta), lazy (the M12 one-evaluation replay), snapshot+tail
//   (strict and lazy, from a checkpoint taken earlier), forced-snapshot (a checkpoint of now, strict
//   and lazy). With the Builder's work counters (contract §6) it also checks fallback coverage, the
//   work-count ratchets and that no partial pass commits a #CIRC!.
//
//   node|bun tests/m13/gate.mjs --host wasm:<engine.wasm>|native:<m13-native> [--only a,b] [--scale n]
//        [--seed n] [--out report.json] [--lock check|write|skip] [--quiet]
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { decode, host } from "./engine.mjs";
import { FAMILIES, history, plan } from "./families.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "../..");
const args = process.argv.slice(2);
const opt = (k, d) => { const i = args.indexOf("--" + k); return i < 0 ? d : args[i + 1]; };
const flag = (k) => args.includes("--" + k);
const runtime = typeof Bun !== "undefined" ? "bun " + Bun.version : "node " + process.versions.node;

export const EXPECT = JSON.parse(readFileSync(join(HERE, "expect.json"), "utf8"));
const RATCHETS = JSON.parse(readFileSync(join(HERE, "ratchets.json"), "utf8"));
/** Contract §5 (Builder interface R1): how each configuration asks for its recalculation path. */
export const REFERENCE = { recalc: "full" };
export const CANDIDATE = JSON.parse(process.env.M13_CANDIDATE_FIELDS ?? '{"recalc":"incremental"}');
const utf8 = new TextEncoder();
const sha = (x) => createHash("sha256").update(x).digest("hex");
const equalBytes = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
const MAX_READ = 10000;

/** The first path where two JSON values differ, for a readable failure. */
export function firstDiff(a, b, path = "") {
  if (a === b) return null;
  if (typeof a !== typeof b || a === null || b === null || typeof a !== "object" || Array.isArray(a) !== Array.isArray(b)) {
    return { path: path || "/", reference: clip(a), candidate: clip(b) };
  }
  const keys = Array.isArray(a) ? [...Array(Math.max(a.length, b.length)).keys()] : [...new Set([...Object.keys(a), ...Object.keys(b)])].sort();
  for (const k of keys) {
    const d = firstDiff(a[k], b[k], path + "/" + k);
    if (d) return d;
  }
  return null;
}
const clip = (v) => { const s = JSON.stringify(v); return s === undefined ? "(absent)" : s.length > 240 ? s.slice(0, 240) + "…" : s; };

function request(tx, handle, fields) {
  const { csv, ...rest } = tx;
  const req = { ...rest, handle, ...fields };
  if (req.op === "apply2" && req.unbounded === undefined) req.unbounded = false;
  return { text: JSON.stringify(req), file: csv === undefined ? undefined : utf8.encode(csv) };
}

const quoteTab = (tab) => (/^[A-Za-z_][A-Za-z0-9_]*$/.test(tab) ? tab : "'" + tab.replace(/'/g, "''") + "'");
const colName = (n) => { let s = ""; for (let c = n; c > 0; c = Math.floor((c - 1) / 26)) s = String.fromCharCode(65 + ((c - 1) % 26)) + s; return s; };

/** Everything a rebuild must reproduce: digest, tabs and names, limit counts, and the read grid. */
export async function snapshot(engine, handle) {
  const digest = await engine.call({ op: "digest", handle });
  const inspect = await engine.call({ op: "inspect", handle });
  const facts = await engine.call({ op: "facts", handle });
  const cells = await engine.call({ op: "cells", handle });
  const boxes = new Map();
  for (const [s, r, c] of cells) {
    const b = boxes.get(s) ?? [r, c, r, c];
    boxes.set(s, [Math.min(b[0], r), Math.min(b[1], c), Math.max(b[2], r), Math.max(b[3], c)]);
  }
  const grid = {};
  for (const [sid, name] of inspect.sheets) {
    const box = boxes.get(sid);
    if (!box) continue;
    const [top, left, bottom, right] = box;
    const width = right - left + 1;
    const band = Math.max(1, Math.floor(MAX_READ / width));
    const rows = [];
    for (let r = top; r <= bottom; r += band) {
      const end = Math.min(bottom, r + band - 1);
      const range = quoteTab(name) + "!" + colName(left) + r + ":" + colName(right) + end;
      const read = await engine.call({ op: "read", handle, ref: range, limit: MAX_READ, formulas: true, display: true, formats: true, spills: true });
      for (let i = 0; i < read.rows; i++) {
        rows.push([r + i, read.values[i], read.formulas[i], read.display[i], read.formats[i], read.spills[i]]);
      }
    }
    grid[sid] = { left, rows };
  }
  return { digest, inspect, facts, grid };
}

/** The first difference between two snapshots, naming the cell. */
export function snapshotDiff(live, other) {
  for (const key of ["digest", "inspect", "facts"]) {
    const d = firstDiff(live[key], other[key]);
    if (d) return { what: key, ...d };
  }
  const sheets = [...new Set([...Object.keys(live.grid), ...Object.keys(other.grid)])];
  for (const sid of sheets) {
    const a = live.grid[sid], b = other.grid[sid];
    if (!a || !b) return { what: "grid", path: "sheet " + sid, reference: a ? "present" : "absent", candidate: b ? "present" : "absent" };
    const byRow = (g) => new Map(g.rows.map((row) => [row[0], row]));
    const ra = byRow(a), rb = byRow(b);
    for (const r of [...new Set([...ra.keys(), ...rb.keys()])].sort((x, y) => x - y)) {
      const x = ra.get(r), y = rb.get(r);
      for (const [i, part] of [[1, "value"], [2, "formula"], [3, "display"], [4, "format"], [5, "spill"]]) {
        const xs = x ? x[i] : [], ys = y ? y[i] : [];
        const n = Math.max(xs.length, ys.length);
        for (let c = 0; c < n; c++) {
          if (JSON.stringify(xs[c]) !== JSON.stringify(ys[c])) {
            const at = colName((x ? a.left : b.left) + c) + r;
            return { what: "grid", path: "sheet " + sid + " " + at + " " + part, reference: clip(xs[c]), candidate: clip(ys[c]), cell: [Number(sid), r, (x ? a.left : b.left) + c] };
          }
        }
      }
    }
  }
  return null;
}

/** The value and spill of one cell in a snapshot, for the D1 reason check. */
export function cellOf(snap, sid, row, c) {
  const g = snap.grid[sid];
  const line = g?.rows.find((x) => x[0] === row);
  if (!line) return { value: ["blank"], spill: null };
  return { value: line[1][c - g.left], spill: line[5][c - g.left] };
}

/** Status of history `id`'s family under expect.json: blocking, or expected-failure with its reason. */
function statusOf(h) {
  const entry = EXPECT.expected[h.id] ?? EXPECT.expected[h.family];
  return entry?.status === "expected-failure" ? entry : null;
}

/** Runs one history; resolves to its record. `faults` lets the controls (controls.mjs) wrap the candidate. */
export async function runHistory(H, h, { faults = null, counters = false, log = () => {} } = {}) {
  const started = performance.now();
  const spec = FAMILIES[h.family];
  const small = h.family !== "fixture-dcf" && h.family !== "fixtures";
  const edits = h.txs.length - h.setup;
  const literal = h.setup === 0;
  const stride = literal ? 1 : small ? Math.max(1, Math.floor(edits / 6)) : edits;
  const middle = h.setup - 1 + Math.floor(edits / 2);
  const record = { id: h.id, family: h.family, txs: h.txs.length, committed: 0, refused: 0, failures: [], tolerated: [], legs: {},
    work: { counted: 0, incremental: 0, fallbacks: {}, sums: {} }, fingerprint: null };
  const hash = createHash("sha256");
  const ref = await H.open();
  const cand0 = await H.open();
  const cand = faults?.wrap ? faults.wrap(cand0) : cand0;
  const fresh = [];
  const open = async () => { const e = await H.open(); fresh.push(e); return faults?.wrapFresh ? faults.wrapFresh(e) : e; };
  counters = counters || !!faults?.counters;
  const leg = (name) => (record.legs[name] = (record.legs[name] ?? 0) + 1);
  const fail = (failure) => { record.failures.push(failure); return failure; };
  try {
    const create = JSON.stringify({ op: "create", clock_ms: "1767225600000", seed: "1" });
    const [ca, cb] = [await ref.raw(create), await cand.raw(create)];
    if (!equalBytes(ca, cb)) { fail({ leg: "live", tx: -1, what: "create reply" }); return record; }
    const { handle, base } = JSON.parse(decode(ca)).ok;
    const journal = [];
    const replay = await open();
    const rh = (await replay.call({ op: "restore", base, deltas: [] })).handle;
    const snaps = [];
    const blocked = statusOf(h);
    for (let k = 0; k < h.txs.length; k++) {
      const tx = h.txs[k];
      const a = request(tx, handle, REFERENCE), b = request(tx, handle, CANDIDATE);
      const ra = await ref.raw(a.text, a.file);
      const rb = await cand.raw(b.text, b.file);
      hash.update(rb);
      if (!equalBytes(ra, rb)) {
        let d;
        try { d = firstDiff(JSON.parse(decode(ra)), JSON.parse(decode(rb))); } catch { d = { path: "bytes" }; }
        fail({ leg: "live", tx: k, what: "reply", ...(d ?? { path: "byte order only" }) });
        return record;
      }
      leg("live");
      const reply = JSON.parse(decode(ra));
      const ok = reply.ok;
      if (!ok || ok.refused) { record.refused++; if (ok?.poisoned) { record.poisoned = k; return record; } continue; }
      record.committed++;
      const [da, db] = [await ref.call({ op: "digest", handle }), await cand.call({ op: "digest", handle })];
      hash.update(db);
      if (da !== db) { fail({ leg: "live", tx: k, what: "digest", reference: da, candidate: db }); return record; }
      if (counters && k >= h.setup) {
        const w = await cand.attempt({ op: "work", handle });
        if (w.ok) {
          record.work.counted++;
          if (w.ok.path === "incremental") record.work.incremental++;
          else record.work.fallbacks[w.ok.fallback ?? "full"] = (record.work.fallbacks[w.ok.fallback ?? "full"] ?? 0) + 1;
          for (const key of ["evaluated", "cellsRead", "cellsHashed", "indexEntries"]) record.work.sums[key] = (record.work.sums[key] ?? 0) + (w.ok[key] ?? 0);
          if (w.ok.path === "incremental" && /#CIRC!/.test(JSON.stringify(ok.changes?.cells ?? []))) {
            fail({ leg: "work", tx: k, what: "a partial pass committed #CIRC!" });
            return record;
          }
        } else fail({ leg: "work", tx: k, what: "work counters answered " + clip(w) });
      }
      journal.push({ delta: ok.delta, file: a.file, k, clock: tx.clock_ms, seed: tx.seed });
      const rr = await replay.attempt({ op: "replay", handle: rh, delta: ok.delta }, a.file);
      const dr = rr.ok === null ? await replay.call({ op: "digest", handle: rh }) : null;
      leg("stream");
      if (dr !== db) {
        const f = { leg: "stream", tx: k, what: rr.ok === null ? "digest" : "replay refused " + clip(rr), reference: dr, candidate: db };
        if (!blocked) { fail(f); return record; }
        record.tolerated.push(f);
        if (!record.toleratedState) record.toleratedState = { live: await snapshot(cand, handle), replay: await snapshot(replay, rh), tx: k };
      }
      if (journal.length && (journal.length % 64 === 0 || (k === h.setup - 1 + Math.floor(edits / 3)))) {
        snaps.push({ at: journal.length, checkpoint: await cand.call({ op: "checkpoint", handle, clock_ms: tx.clock_ms, seed: tx.seed }) });
      }
      const cold = k === h.txs.length - 1 || k === h.setup - 1 || (k >= h.setup && (k - h.setup + 1) % stride === 0);
      if (!cold) continue;
      const live = await snapshot(cand, handle);
      const refLive = await snapshot(ref, handle);
      const dl = snapshotDiff(refLive, live);
      if (dl) { fail({ leg: "live", tx: k, what: "read grid", ...dl }); return record; }
      const strict = literal || k === h.txs.length - 1 || (k >= middle && k < middle + stride);
      for (const rebuild of await rebuilds(open, base, journal, snaps, cand, handle, tx, strict)) {
        leg(rebuild.leg);
        const d = snapshotDiff(live, rebuild.snap);
        if (!d) continue;
        const f = { leg: rebuild.leg, tx: k, ...d };
        if (blocked) { record.tolerated.push(f); continue; }
        if (rebuild.leg.includes("lazy") && d.what === "digest" && (EXPECT.lazyAllowed[h.id] || EXPECT.lazyAllowed[h.family] || circOnly(live, rebuild.snap))) {
          // A lazy rebuild whose digest differs is discarded by the Worker, which then replays
          // strictly (m12 §10): slower, never wrong. Allowed only where expect.json names the case;
          // a lazy rebuild that matches the digest must still match everything else.
          record.lazyFallbacks = (record.lazyFallbacks ?? 0) + 1;
          continue;
        }
        fail(f);
        return record;
      }
      for (const e of fresh.splice(1)) e.close();
    }
    if (blocked) checkExpected(h, blocked, record);
  } catch (error) {
    fail({ leg: "harness", what: String(error?.stack ?? error).slice(0, 600) });
  } finally {
    for (const e of [ref, cand0, ...fresh]) e.close();
    record.fingerprint = hash.digest("hex");
    record.ms = Math.round(performance.now() - started);
  }
  return record;
}

/**
 * A lazy rebuild that differs from live only where live holds #CIRC! and the rebuild #ERROR! (a
 * checkpoint carries values as .xlsx, which has no #CIRC!; found by this gate on main, contract
 * §3.3). Its digest differs, so the Worker discards it and replays strictly: slower, not wrong.
 */
function circOnly(live, other) {
  const swap = (snap) => JSON.stringify(snap.grid).replaceAll('["error","#CIRC!"]', '["error","#ERROR!"]').replaceAll('"#CIRC!"', '"#ERROR!"');
  return JSON.stringify(live.grid).includes("#CIRC!") && swap(live) === swap(other) &&
    JSON.stringify([live.inspect, live.facts]) === JSON.stringify([other.inspect, other.facts]);
}

async function rebuilds(open, base, journal, snaps, cand, handle, tx, strict) {
  const out = [];
  const deltas = journal.map((j) => j.delta);
  const hasFile = journal.some((j) => j.file);
  const strictFrom = async (start, from) => {
    const e = await open();
    let h;
    if (!hasFile) h = (await e.call({ op: "restore", base, deltas: deltas.slice(from), ...start })).handle;
    else {
      h = (await e.call({ op: "restore", base, deltas: [], ...start })).handle;
      for (const j of journal.slice(from)) await e.call({ op: "replay", handle: h, delta: j.delta }, j.file);
    }
    return { e, h };
  };
  const lazyFrom = async (start, from) => {
    const e = await open();
    const h = (await e.call({ op: "restore", base, deltas: [], ...start, lazy: true })).handle;
    for (const j of journal.slice(from)) await e.call({ op: "replay", handle: h, lazy: true, delta: j.delta }, j.file);
    return { e, h };
  };
  let r;
  if (strict) {
    // the stream leg already checked a strict replay after every transaction; this is the
    // Worker's cold restore with every delta, at the middle and the end
    r = await strictFrom({}, 0);
    out.push({ leg: "cold-strict", snap: await snapshot(r.e, r.h) });
  }
  r = await lazyFrom({}, 0);
  out.push({ leg: "lazy", snap: await snapshot(r.e, r.h) });
  const snap = snaps.filter((s) => s.at < journal.length).at(-1);
  if (snap) {
    r = await strictFrom({ checkpoint: snap.checkpoint }, snap.at);
    out.push({ leg: "snapshot-tail", snap: await snapshot(r.e, r.h) });
    r = await lazyFrom({ checkpoint: snap.checkpoint }, snap.at);
    out.push({ leg: "snapshot-tail-lazy", snap: await snapshot(r.e, r.h) });
  }
  const now = await cand.call({ op: "checkpoint", handle, clock_ms: tx.clock_ms, seed: tx.seed });
  r = await strictFrom({ checkpoint: now }, journal.length);
  out.push({ leg: "forced-snapshot", snap: await snapshot(r.e, r.h) });
  r = await lazyFrom({ checkpoint: now }, journal.length);
  out.push({ leg: "forced-snapshot-lazy", snap: await snapshot(r.e, r.h) });
  return out;
}

/** An expected failure must fail, and for its stated reason (contract §4). */
export function checkExpected(h, entry, record) {
  if (!record.tolerated.length) {
    if (entry.mustFail) record.failures.push({ leg: "expected-failure", what: "XPASS: " + h.id + " no longer fails; it is fixed, so set its status to blocking in tests/m13/expect.json (" + entry.flips + ")" });
    return;
  }
  if (!entry.mustFail) return;
  const s = record.toleratedState;
  if (!s) { record.failures.push({ leg: "expected-failure", what: h.id + " failed outside the strict replay: " + clip(record.tolerated[0]) }); return; }
  const why = reasons[entry.reason]?.(s);
  if (why !== true) record.failures.push({ leg: "expected-failure", what: h.id + " failed for another reason than " + entry.reason + ": " + why });
}

const isSpillError = (v) => JSON.stringify(v).includes("#SPILL!");
const spills = (cell, rows, cols) => cell.spill && cell.spill.rows === rows && cell.spill.cols === cols && !isSpillError(cell.value);
/** CHIS-176 §0 D1: live keeps the entered order (A3 wins, C1 #SPILL!); replay takes sheet order (C1 wins). */
const reasons = {
  "d1-anchor-order": ({ live, replay, tx }) => {
    const [lc1, la3, rc1, ra3] = [cellOf(live, 1, 1, 3), cellOf(live, 1, 3, 1), cellOf(replay, 1, 1, 3), cellOf(replay, 1, 3, 1)];
    const ok = tx === 3 && isSpillError(lc1.value) && spills(la3, 1, 3) && spills(rc1, 3, 1) && isSpillError(ra3.value);
    return ok || "at tx " + tx + " live C1 " + clip(lc1) + " A3 " + clip(la3) + "; replay C1 " + clip(rc1) + " A3 " + clip(ra3);
  },
};

/** Whether the engine answers the contract §6 work counters (Builder interface W1). */
export async function probeCounters(H) {
  const e = await H.open();
  try {
    const h = (await e.call({ op: "create", clock_ms: "0", seed: "1" })).handle;
    await e.call({ op: "apply2", handle: h, entries: [{ ref: "Sheet1!A1", input: "1" }], unbounded: false, clock_ms: "1", seed: "1", ...CANDIDATE });
    const w = await e.attempt({ op: "work", handle: h });
    return w.ok ? w.ok : null;
  } finally { e.close(); }
}

/** Contract §6: the share of committed transactions on the incremental path, per family. */
export function coverageCheck(byFamily, probe, expect, failures) {
  const lines = [];
  const required = expect.incremental === "required";
  if (!probe) {
    if (required) failures.push("expect.json requires the incremental path, but the engine has no work counters (contract §6 W1)");
    return ["SKIPPED: no work counters (W1)"];
  }
  if (!probe.modes?.includes("incremental")) {
    if (required) failures.push("expect.json requires the incremental path, but the work counters report modes " + clip(probe.modes));
    return ["SKIPPED: the engine reports no incremental mode"];
  }
  for (const family of Object.keys(expect.minIncremental)) {
    if (required && !byFamily[family]?.counted) failures.push("coverage: no counted transactions for " + family);
  }
  for (const [family, f] of Object.entries(byFamily)) {
    if (!f.counted) continue;
    const min = expect.minIncremental[family] ?? 0;
    const share = f.incremental / f.counted;
    lines.push(family + " " + f.incremental + "/" + f.counted + " (" + (100 * share).toFixed(0) + "%, min " + (100 * min).toFixed(0) + "%) " + JSON.stringify(f.fallbacks));
    if (share < min) failures.push("coverage: " + family + " took the incremental path on " + f.incremental + " of " + f.counted + " committed transactions, under the minimum " + min);
  }
  return lines;
}

/** The blocking seed scripts/seeds.sh commits for M13 (the lock is for it alone). */
export const COMMITTED_SEED = /^committed_seed M13_SEED (\d+) /m.exec(readFileSync(join(ROOT, "scripts/seeds.sh"), "utf8"))[1];

async function main() {
  const seed = opt("seed") ?? process.env.M13_SEED ?? COMMITTED_SEED;
  const scale = +(opt("scale") ?? process.env.M13_SCALE ?? "1");
  const only = opt("only")?.split(",");
  const quiet = flag("quiet");
  const committedSet = seed === COMMITTED_SEED && scale === 1;
  const lockMode = opt("lock", committedSet ? "check" : "skip");
  const lockFile = join(HERE, "histories.lock");
  const lockLines = (hs) => hs.map((h) => sha(JSON.stringify(h.txs)) + "  " + h.id);
  if (lockMode === "write" || flag("lock-only")) {
    const all = lockLines(plan({}).map(([f, i]) => history(COMMITTED_SEED, f, i))).join("\n") + "\n";
    if (lockMode === "write") { writeFileSync(lockFile, all); console.log("M13 wrote " + lockFile); return; }
    const same = readFileSync(lockFile, "utf8") === all;
    console.log("M13 history lock: " + (same ? "every blocking history matches tests/m13/histories.lock" : "FAIL drift from tests/m13/histories.lock (the Gatekeeper regenerates it with --lock write)"));
    process.exitCode = same ? 0 : 1;
    return;
  }
  const hists = plan({ scale, only }).map(([f, i]) => history(seed, f, i, scale));
  if (opt("export")) {
    mkdirSync(dirname(opt("export")), { recursive: true });
    writeFileSync(opt("export"), JSON.stringify(hists));
    console.log("M13 exported " + hists.length + " histories to " + opt("export"));
    return;
  }
  const H = host(opt("host") ?? "wasm:" + join(ROOT, "sheets/worker/dist/engine.wasm"));
  const failures = [];
  if (lockMode === "check") {
    const locked = new Set(readFileSync(lockFile, "utf8").trim().split("\n"));
    const drift = lockLines(hists).filter((line) => !locked.has(line));
    if (drift.length) failures.push("history drift: " + drift.length + " histories differ from tests/m13/histories.lock, first " + drift[0].split("  ")[1] + " (the Gatekeeper regenerates the lock with --lock write)");
  }
  const probe = await probeCounters(H);
  const counters = !!probe;
  if (flag("production") && counters) failures.push("the production engine answers the work op: contract §5 W1 compiles only in test builds");
  console.log("M13 " + runtime + " " + H.label + " seed " + seed + " scale " + scale + ": " + hists.length + " histories, " +
    hists.reduce((t, h) => t + h.txs.length, 0) + " transactions; work counters " + (counters ? "present " + clip(probe) : "absent (contract §6 W1: coverage and ratchets SKIPPED)"));
  const records = [];
  for (const h of hists) {
    const rec = await runHistory(H, h, { counters });
    records.push(rec);
    const status = rec.failures.length ? "FAIL" : rec.tolerated.length ? "expected-failure" : "ok";
    if (!quiet || rec.failures.length) {
      console.log("M13 " + status.padEnd(16) + h.id.padEnd(30) + " tx " + rec.committed + "/" + rec.txs + " refused " + rec.refused + (rec.lazyFallbacks ? " lazy-fallbacks " + rec.lazyFallbacks : "") +
        (rec.poisoned !== undefined ? " poisoned@" + rec.poisoned : "") + " legs " + JSON.stringify(rec.legs) + " " + rec.ms + " ms" +
        (counters ? " incremental " + rec.work.incremental + "/" + rec.work.counted : ""));
    }
    for (const f of rec.failures) failures.push(h.id + ": " + clip(f));
    for (const t of rec.tolerated.slice(0, 2)) console.log("M13   tolerated " + h.id + ": " + clip(t));
    if (rec.failures.length && !flag("no-repro")) {
      const dir = join(ROOT, "target/m13/repro");
      mkdirSync(dir, { recursive: true });
      const last = Math.max(...rec.failures.map((f) => f.tx ?? -1));
      const file = join(dir, h.id.replace(/\W+/g, "_") + ".json");
      writeFileSync(file, JSON.stringify({ seed, history: h.id, failure: rec.failures[0], txs: h.txs.slice(0, last + 1) }, null, 1));
      console.log("M13   repro " + file);
    }
  }
  // Fallback coverage and work-count ratchets (contract §6, §7)
  const byFamily = {};
  for (const rec of records) {
    const f = (byFamily[rec.family] ??= { counted: 0, incremental: 0, sums: {}, fallbacks: {} });
    f.counted += rec.work.counted; f.incremental += rec.work.incremental;
    for (const [k, v] of Object.entries(rec.work.sums)) f.sums[k] = (f.sums[k] ?? 0) + v;
    for (const [k, v] of Object.entries(rec.work.fallbacks)) f.fallbacks[k] = (f.fallbacks[k] ?? 0) + v;
  }
  const coverage = coverageCheck(byFamily, probe, EXPECT, failures);
  const ratchet = [];
  if (counters && lockMode === "check") {
    for (const [family, f] of Object.entries(byFamily)) {
      const committed = RATCHETS.families?.[family];
      if (!committed) { failures.push("ratchet: no committed counts for " + family + "; measured " + JSON.stringify(f.sums) + " (the Gatekeeper commits them in tests/m13/ratchets.json)"); continue; }
      for (const [k, v] of Object.entries(f.sums)) if (committed[k] !== undefined && v > committed[k]) failures.push("ratchet: " + family + " " + k + " " + v + " > committed " + committed[k]);
    }
  } else ratchet.push(counters ? "SKIPPED: not the committed seed set" : "SKIPPED: no work counters (W1)");
  const totalMs = records.reduce((t, r) => t + r.ms, 0);
  const legs = {};
  for (const r of records) for (const [k, v] of Object.entries(r.legs)) legs[k] = (legs[k] ?? 0) + v;
  console.log("M13 coverage: " + coverage.join("; "));
  if (ratchet.length) console.log("M13 ratchets: " + ratchet.join("; "));
  console.log("M13 checks " + JSON.stringify(legs) + " in " + (totalMs / 1000).toFixed(1) + " s");
  if (opt("out")) {
    mkdirSync(dirname(opt("out")), { recursive: true });
    writeFileSync(opt("out"), JSON.stringify({ runtime, host: H.label, seed, scale, counters: probe, records: records.map(({ toleratedState, ...r }) => r), failures }, null, 1));
  }
  for (const f of failures) console.log("M13 FAIL " + f);
  console.log("M13 " + runtime + ": " + failures.length + " failures");
  process.exitCode = failures.length ? 1 : 0;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) await main();
