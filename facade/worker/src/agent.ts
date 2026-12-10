// Variant B: Cloudflare agents McpAgent (deprecated, feature-frozen upstream) hosting the same FacadeHost.
// McpAgent keys one DO per MCP session (streamable-http:<sessionId>), not per workbook.
import { McpAgent } from "agents/mcp";
import { FacadeHost, newServer } from "./core";

interface Env {
  FACADE_AGENT: DurableObjectNamespace<FacadeAgent>;
}

export class FacadeAgent extends McpAgent<Env> {
  server = newServer();
  host?: FacadeHost;
  async init() {
    this.host = new FacadeHost(this.ctx.storage.sql);
    this.host.register(this.server);
  }
}

const mcp = FacadeAgent.serve("/mcp", { binding: "FACADE_AGENT" });
export default {
  fetch(request: Request, env: Env, ctx: ExecutionContext) {
    return mcp.fetch(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
