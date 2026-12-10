# facade/worker (M6 spike)

TypeScript MCP server that hosts the facade WASM (`crates/engine-facade-wasm`) inside Cloudflare workerd.
Only the facade's domain tools are exposed; the WASM exports no cell/batch access.

- `src/core.ts`: `FacadeHost`: `initSync` + `Facade` load/restore, tool registration on the SDK low-level `Server`
  (JSON Schemas passed through unchanged), outcome mapping, journal persisted append-only to DO SQLite.
- `src/index.ts` (default, `wrangler.jsonc`): Worker routes `POST /mcp/<workbook>` to one SQLite-backed
  Durable Object per workbook; the DO serves stateless Streamable HTTP (`WebStandardStreamableHTTPServerTransport`,
  JSON responses). `/admin/<wb>/{stats,evict}` exist for the spike only (`ADMIN_ENABLED=1`).
- `src/agent.ts` (`wrangler.agent.jsonc`): same host under `agents`' `McpAgent` (deprecated upstream; one DO per MCP session).
- `client.mjs`: scripted MCP client (SDK `Client` + `StreamableHTTPClientTransport`) with assertions and latency stats.
- `run-demo.sh`: prepare, wrangler dev, client, inspector CLI, restart + journal restore check, dry-run bundle sizes.

```sh
npm ci
(cd ../.. && facade/build-wasm.sh)   # or set FACADE_PKG=<dir with engine_facade_wasm*.{js,wasm}>
./run-demo.sh 60                      # everything lands in out/
```
