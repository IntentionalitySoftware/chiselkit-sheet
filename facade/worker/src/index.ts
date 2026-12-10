import { DurableObject } from "cloudflare:workers";
import { WebStandardStreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/webStandardStreamableHttp.js";
import { FacadeHost, newServer } from "./core";

interface Env {
  FACADE: DurableObjectNamespace<FacadeObject>;
  ADMIN_ENABLED?: string;
}

export class FacadeObject extends DurableObject<Env> {
  private host?: FacadeHost;
  private coldStartMs = 0;

  private ensureHost(): FacadeHost {
    if (!this.host) {
      const t = performance.now();
      this.host = new FacadeHost(this.ctx.storage.sql);
      this.coldStartMs = performance.now() - t;
    }
    return this.host;
  }

  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/admin/")) {
      const op = url.pathname.split("/").pop();
      if (op === "stats") { const h = this.ensureHost(); return Response.json({ ...h.stats, coldStartMs: this.coldStartMs, journalRows: h.journalRows }); }
      if (op === "evict") { this.ctx.abort("evict requested"); return new Response("unreachable"); }
      return new Response("not found", { status: 404 });
    }
    const t0 = performance.now();
    const server = this.ensureHost().register(newServer());
    const transport = new WebStandardStreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
    await server.connect(transport);
    const res = await transport.handleRequest(request);
    const headers = new Headers(res.headers);
    headers.set("server-timing", `do;dur=${(performance.now() - t0).toFixed(3)}`);
    return new Response(res.body, { status: res.status, headers });
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const m = url.pathname.match(/^\/mcp(?:\/([A-Za-z0-9_-]{1,64}))?\/?$/);
    if (m) return env.FACADE.get(env.FACADE.idFromName(m[1] ?? "demo")).fetch(request);
    const a = url.pathname.match(/^\/admin\/([A-Za-z0-9_-]{1,64})\/(stats|evict)$/);
    if (a && env.ADMIN_ENABLED === "1") {
      try { return await env.FACADE.get(env.FACADE.idFromName(a[1])).fetch(request); }
      catch (e) { return Response.json({ evicted: true, error: String(e) }); }
    }
    if (url.pathname === "/") return new Response("chiselkit facade MCP: POST /mcp/<workbook>\n");
    return new Response("not found", { status: 404 });
  },
} satisfies ExportedHandler<Env>;
