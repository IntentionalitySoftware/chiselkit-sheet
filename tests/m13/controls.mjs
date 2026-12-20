// M13 controls (docs/contracts/m13.md §8): known faults the gate must catch, each for its stated
// reason, on every run. A gate that has never failed proves nothing; these run before the gate itself
// and the step fails if any fault goes unnoticed or is noticed for another reason.
//   node|bun tests/m13/controls.mjs --host wasm:<engine.wasm>|native:<m13-native>
import { createHash } from "node:crypto";
import { host } from "./engine.mjs";
import { history } from "./families.mjs";
import { checkExpected, COMMITTED_SEED, coverageCheck, digestStatus, EXPECT, ratchetCheck, runHistory, winnerCheck } from "./gate.mjs";

const args = process.argv.slice(2);
const H = host(args[args.indexOf("--host") + 1]);
const SEED = COMMITTED_SEED;
const utf8 = new TextEncoder(), dec = new TextDecoder();

/** An engine whose replies (or requests) a fault rewrites. */
function intercept(engine, { reply, request } = {}) {
  const w = Object.create(engine);
  w.raw = async (text, file) => {
    const req = JSON.parse(text);
    const sent = request ? request(req) : req;
    const bytes = await engine.raw(JSON.stringify(sent), file);
    return reply ? reply(req, bytes) : bytes;
  };
  return w;
}
const json = (bytes) => JSON.parse(dec.decode(bytes));
const bytes = (value) => utf8.encode(JSON.stringify(value));

/**
 * Contract §2.5: a stand-in for the B1 v2 digest until the Builder's exists. Version 1 is today's
 * digest; version 2, and the default, is SHA-256 of "v2|" and it: a different string that changes
 * exactly when v1 does.
 */
function simulatedV2(engine) {
  return intercept(engine, { reply: (req, b) => {
    if (req.op !== "digest" || req.version === 1) return b;
    const r = json(b);
    if (typeof r.ok !== "string") return b;
    return bytes({ ok: createHash("sha256").update("v2|" + r.ok).digest("hex") });
  } });
}
const V2 = { label: H.label + " (simulated v2 digest)", open: async () => simulatedV2(await H.open()) };

const CASES = [
  {
    name: "skipped dependent: the candidate leaves one recomputed cell out of its ChangeSet",
    family: "ledger", expect: (f) => f.leg === "live" && f.what === "reply" && f.path.startsWith("/ok/changes/cells"),
    faults: { wrap: (e) => intercept(e, { reply: (req, b) => {
      if (req.op !== "apply2") return b;
      const r = json(b);
      if (r.ok?.changes?.cells?.length > 1) { r.ok.changes.cells.splice(1, 1); return bytes(r); }
      return b;
    } }) },
  },
  {
    name: "stale value: the candidate's digest lags one transaction",
    family: "volatile", expect: (f) => f.leg === "live" && f.what === "digest",
    faults: { wrap: (e) => { let last = null; return intercept(e, { reply: (req, b) => {
      if (req.op !== "digest") return b;
      const now = b; const out = last ?? now; last = now; return out;
    } }); } },
  },
  {
    name: "wrong ChangeSet entry: one changed cell reports a stale after-value",
    family: "report", expect: (f) => f.leg === "live" && f.what === "reply" && /\/ok\/changes\/cells\/\d+\/value/.test(f.path),
    faults: { wrap: (e) => intercept(e, { reply: (req, b) => {
      if (req.op !== "apply2") return b;
      const r = json(b);
      const cell = r.ok?.changes?.cells?.find((c) => c.value?.[0] === "number");
      if (cell) { cell.value = ["number", "0000000000000000"]; return bytes(r); }
      return b;
    } }) },
  },
  {
    name: "stale spill: the candidate's grid keeps an old spill shape while values and digest agree",
    family: "spills", expect: (f) => f.leg === "live" && f.what === "grid" && f.path.endsWith("spill"),
    faults: { wrap: (e) => intercept(e, { reply: (req, b) => {
      if (req.op !== "read" || !req.spills) return b;
      const r = json(b);
      for (const row of r.ok.spills) { const i = row.findIndex((x) => x && x.rows > 1); if (i >= 0) { row[i] = { rows: row[i].rows - 1, cols: row[i].cols }; return bytes(r); } }
      return b;
    } }) },
  },
  {
    name: "lost row: a cold restore drops the newest journal row",
    family: "dynrefs", expect: (f) => f.leg === "cold-strict",
    faults: { wrapFresh: (e) => intercept(e, { request: (req) => (req.op === "restore" && req.deltas?.length && !req.checkpoint ? { ...req, deltas: req.deltas.slice(0, -1) } : req) }) },
  },
  {
    name: "lost row: the streamed replay skips every seventh row",
    family: "structural", expect: (f) => f.leg === "stream",
    faults: { wrapFresh: (e) => { let n = 0; return intercept(e, { request: (req) => (req.op === "replay" && !req.lazy && ++n % 7 === 0 ? { ...req, delta: { ...req.delta, edits: [] } } : req) }); } },
  },
  {
    name: "bad snapshot: a checkpoint restore loses a defined name",
    family: "dynrefs", expect: (f) => f.leg.startsWith("forced-snapshot") || f.leg.startsWith("snapshot-tail"),
    faults: { wrapFresh: (e) => intercept(e, { request: (req) => {
      if (req.op !== "restore" || !req.checkpoint) return req;
      const cp = JSON.parse(req.checkpoint);
      cp.names = cp.names.filter((n) => n[0] !== "Rate");
      return { ...req, checkpoint: JSON.stringify(cp) };
    } }) },
  },
  {
    name: "a partial pass commits #CIRC! (work counters claim the incremental path)",
    family: "cycles", expect: (f) => f.leg === "work" && f.what.includes("#CIRC!"),
    faults: { counters: true, wrap: (e) => intercept(e, { reply: (req, b) => (req.op === "work" ? bytes({ ok: { path: "incremental", fallback: null, evaluated: 1 } }) : b) }) },
  },
];

/** Each a fault in the B1 digest the mixed v1/v2 leg (contract §2.5) must catch, on the simulated v2 host. */
const MIXED = [
  {
    name: "v1 lost after the upgrade: digest version 1 answers the v2 string",
    family: "ledger", expect: (f) => f.leg === "digest-mixed" && f.what === "v1 digest",
    faults: { wrap: (e) => intercept(e, { request: (req) => (req.op === "digest" && req.version === 1 ? { ...req, version: 2 } : req) }) },
  },
  {
    name: "a stale v2 block: both sessions' v2 digest misses the third write's change",
    family: "ledger", expect: (f) => f.leg === "digest-mixed" && f.what.includes("disagree"),
    faults: (() => {
      const stale = (e) => { let writes = 0, last = null, kept = null; return intercept(e, { reply: (req, b) => {
        if (req.op === "apply2" || req.op === "import") { writes++; return b; }
        if (req.op !== "digest" || req.version === 1) return b;
        const now = json(b).ok;
        if (writes !== 3) { last = now; kept = null; return b; }
        kept ??= last;
        return bytes({ ok: kept });
      } }); };
      return { wrap: stale, wrapRef: stale };
    })(),
  },
  {
    name: "an old snapshot verified with v2: a checkpoint restore answers version 1 with the v2 string",
    family: "ledger", expect: (f) => f.leg === "digest-mixed" && f.what.startsWith("snapshot from a v1 row"),
    faults: { wrapFresh: (e) => { let fromCheckpoint = false; return intercept(e, { request: (req) => {
      if (req.op === "restore") fromCheckpoint = !!req.checkpoint;
      return fromCheckpoint && req.op === "digest" && req.version === 1 ? { ...req, version: 2 } : req;
    } }); } },
  },
];

const failures = [];
// the simulated v2 host passes the mixed leg (no false alarm), and runs it
{
  const rec = await runHistory(V2, history(SEED, "ledger", 0), { mixed: true });
  const ok = !rec.failures.length && rec.legs["digest-mixed"] > 0;
  console.log("M13 control " + (ok ? "caught " : "MISSED ") + "a correct v2 digest passes the mixed v1/v2 leg -> " + JSON.stringify({ legs: rec.legs, failures: rec.failures }).slice(0, 200));
  if (!ok) failures.push("mixed clean");
}
for (const c of MIXED) {
  const rec = await runHistory(V2, history(SEED, c.family, 0), { faults: c.faults, mixed: true });
  const first = rec.failures[0];
  const caught = first && c.expect(first);
  console.log("M13 control " + (caught ? "caught " : "MISSED ") + c.name + (first ? " -> " + JSON.stringify(first).slice(0, 200) : " (no failure)"));
  if (!caught) failures.push(c.name);
}
for (const c of CASES) {
  const h = history(SEED, c.family, 0);
  const rec = await runHistory(H, h, { faults: c.faults });
  const first = rec.failures[0];
  const caught = first && c.expect(first);
  console.log("M13 control " + (caught ? "caught " : "MISSED ") + c.name + (first ? " -> " + JSON.stringify(first).slice(0, 200) : " (no failure)"));
  if (!caught) failures.push(c.name);
}

// coverage: an engine that always falls back cannot pass (contract §6)
{
  const f = [];
  coverageCheck({ "fixture-dcf": { counted: 40, incremental: 0, fallbacks: { full: 40 } } }, { modes: ["full", "incremental"] },
    { ...EXPECT, minIncremental: { "fixture-dcf": 0.8 } }, f);
  const ok = f.length === 1 && f[0].startsWith("coverage: fixture-dcf");
  console.log("M13 control " + (ok ? "caught " : "MISSED ") + "always fallback: coverage under the family minimum" + " -> " + JSON.stringify(f));
  if (!ok) failures.push("always fallback");
  const g = [];
  coverageCheck({}, { modes: ["full"] }, { ...EXPECT, incremental: "required" }, g);
  const ok2 = g.length === 1;
  console.log("M13 control " + (ok2 ? "caught " : "MISSED ") + "incremental required but the engine reports only full" + " -> " + JSON.stringify(g));
  if (!ok2) failures.push("required but absent");
}

// digest staging (contract §2.5): v2 required but absent, and v2 present while still marked absent
{
  const f = [], g = [], q = [];
  digestStatus({ v2: false }, { ...EXPECT, digest: { ...EXPECT.digest, v2: "required" } }, f);
  digestStatus({ v2: true }, { ...EXPECT, digest: { ...EXPECT.digest, v2: "absent" } }, g);
  digestStatus({ v2: false }, { ...EXPECT, digest: { ...EXPECT.digest, v2: "absent" } }, q);
  const ok = f.length === 1 && g.length === 1 && g[0].includes("required") && !q.length;
  console.log("M13 control " + (ok ? "caught " : "MISSED ") + "v2 digest required but absent, and present while marked absent -> " + JSON.stringify([...f, ...g]).slice(0, 200));
  if (!ok) failures.push("digest staging");
}

// ratchets (contract §7): a sum above its committed value fails; a missing family fails once required, not while pending
{
  const fam = { ledger: { sums: { evaluated: 10, cellsRead: 5 } } };
  const f = [], g = [], q = [];
  ratchetCheck(fam, { families: { ledger: { evaluated: 9, cellsRead: 5 } } }, EXPECT, f);
  ratchetCheck(fam, { families: {} }, { ...EXPECT, ratchets: "required" }, g);
  const pending = ratchetCheck(fam, { families: {} }, { ...EXPECT, ratchets: "pending" }, q);
  const ok = f.length === 1 && f[0].includes("evaluated 10 > committed 9") && g.length === 1 && !q.length && pending.length === 1;
  console.log("M13 control " + (ok ? "caught " : "MISSED ") + "a work sum over its ratchet, and a family with no committed sums once required -> " + JSON.stringify([...f, ...g]).slice(0, 200));
  if (!ok) failures.push("ratchets");
}

// expected failure: D1 fixed (no tolerated difference) is an XPASS, and a different reason is a failure
{
  const entry = EXPECT.expected.d1;
  const xpass = { failures: [], tolerated: [] };
  checkExpected({ id: "d1" }, entry, xpass);
  const ok = xpass.failures.length === 1 && xpass.failures[0].what.startsWith("XPASS");
  console.log("M13 control " + (ok ? "caught " : "MISSED ") + "D1 passes while marked expected-failure (XPASS)");
  if (!ok) failures.push("xpass");
  const rec = await runHistory(H, history(SEED, "literal", 0), {});
  const other = { failures: [], tolerated: rec.tolerated, toleratedState: { ...rec.toleratedState, tx: 2 } };
  checkExpected({ id: "d1" }, entry, other);
  const ok2 = other.failures.length === 1 && other.failures[0].what.includes("another reason");
  console.log("M13 control " + (ok2 ? "caught " : "MISSED ") + "D1 fails for a reason other than the stated one");
  if (!ok2) failures.push("other reason");
  // decision A (sheet order wins): today's live D1 (entered order) loses; its strict replay (sheet order) wins
  const lost = winnerCheck({ id: "d1" }, rec.toleratedState.live), won = winnerCheck({ id: "d1" }, rec.toleratedState.replay);
  const ok3 = EXPECT.expected.d1.winner !== "sheet-order" || (lost !== null && won === null);
  console.log("M13 control " + (ok3 ? "caught " : "MISSED ") + "D1 live in entered order breaks decision A (sheet order wins) -> " + JSON.stringify(lost).slice(0, 200));
  if (!ok3) failures.push("winner");
}

console.log("M13 controls: " + failures.length + " missed");
process.exitCode = failures.length ? 1 : 0;
