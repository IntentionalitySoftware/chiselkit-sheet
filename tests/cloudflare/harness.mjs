// Staging-only Cloudflare harness around the unchanged M6/M7 Worker (dist/worker.mjs).
//
// A deployed Worker cannot carry a fixture bundle as a `text` binding: Cloudflare
// refuses plain-text bindings over 5.1 kB (API code 10054; the DCF bundle is
// 698 kB). Here each bundle ships as a Text module in the script instead, and one
// SQLite Durable Object class per bundle passes it to FacadeObject as env.BUNDLE.
// FacadeObject itself, its journal and receipts, and the MCP framing are untouched.
//
// /mcp/<prefix>-<name> routes to the class for that prefix. A request that
// carries x-chiselkit-inspect equal to the INSPECT_TOKEN secret gets a read-only
// dump of the object's journal and receipt rows instead; it never opens the facade.
import { FacadeObject } from "./worker.mjs";
import DCF from "./dcf.bundle.txt";
import FREIGHT from "./freight.bundle.txt";
import BIG from "./big.bundle.txt";

const ROUTE = /^\/mcp\/([A-Za-z0-9._~-]{1,128})$/;
const CLASSES = { dcf: "FACADE_DCF", fr: "FACADE_FREIGHT", big: "FACADE_BIG" };

function inspect(ctx) {
  const sql = ctx.storage.sql;
  const tables = sql.exec("SELECT name FROM sqlite_master WHERE type = 'table'").toArray().map((r) => r.name);
  const journal = sql.exec("SELECT seq, delta, length(delta) AS bytes FROM journal ORDER BY seq").toArray();
  const receipts = sql.exec("SELECT request_id, tx, result FROM receipts ORDER BY request_id").toArray();
  const commitment = tables.includes("state_commitment")
    ? sql.exec("SELECT digest FROM state_commitment").toArray().map((r) => r.digest)
    : [];
  return new Response(JSON.stringify({ tables, journal, receipts, commitment, databaseSize: sql.databaseSize }), {
    headers: { "content-type": "application/json" },
  });
}

function withBundle(bundle) {
  return class extends FacadeObject {
    constructor(ctx, env) {
      super(ctx, { ...env, BUNDLE: bundle });
    }

    async fetch(request) {
      const token = request.headers.get("x-chiselkit-inspect");
      if (token === null) return super.fetch(request);
      if (!this.env.INSPECT_TOKEN || token !== this.env.INSPECT_TOKEN) return new Response("forbidden", { status: 403 });
      return inspect(this.ctx);
    }
  };
}

export const FacadeDcf = withBundle(DCF);
export const FacadeFreight = withBundle(FREIGHT);
export const FacadeBig = withBundle(BIG);

export default {
  async fetch(request, env) {
    const match = ROUTE.exec(new URL(request.url).pathname);
    if (!match) return new Response("not found", { status: 404 });
    if (request.method !== "POST") return new Response("method not allowed", { status: 405, headers: { allow: "POST" } });
    const binding = CLASSES[match[1].split("-")[0]];
    if (!binding) return new Response("not found", { status: 404 });
    const ns = env[binding];
    return ns.get(ns.idFromName(match[1])).fetch(request);
  },
};
