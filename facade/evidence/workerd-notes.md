# M6 spike: TS MCP server on workerd hosting the facade WASM (facade/worker/)

Author: subagent "worker". Written 2026-12-10 ~19:35 UTC. Nothing committed or pushed; all code is uncommitted under
`facade/worker/` in /workspace/chiselkit-sheet (branch spike/m6-facade). Raw artifacts copied to `~/.capy/work/m6/worker-out/`.

## Verdict

It works end to end on the lead's real wasm (~/.capy/work/m6/pkg, byte-identical to my own build of crates/engine-facade-wasm):
wrangler dev (workerd 1.20261208.1) → Worker → one SQLite-backed Durable Object per workbook → SDK 1.32.2 low-level `Server`
with the facade's tools registered from `JSON.parse(facade.tools())`, schemas unchanged. tools/list shows exactly the
5 domain tools; set_cell/apply_batch/get_cell/cell_value fail with JSON-RPC -32602 `Unknown tool: X`; out-of-range,
wrong-type, missing-required and smuggled extra properties all return `isError:true`; the DCF constraint fires; state survives both a
forced DO eviction (`ctx.abort()`) and a full wrangler restart by replaying the journal from DO SQLite. All 25 + 2 assertions pass.

**Recommendation: plain Worker + SQLite DO + SDK low-level Server over stateless Streamable HTTP (src/index.ts). Do not use McpAgent.**
McpAgent also works (variant B, same assertions pass) but it is deprecated/feature-frozen upstream, keys one DO per MCP *session*
(so a reconnecting client gets a fresh workbook; measured below), and bloats the JS bundle 5x (3.5 MB vs 0.69 MB).

## Layout (all under facade/worker/)

| file | role |
|---|---|
| src/core.ts | `FacadeHost`: `initSync({module})` once per isolate, `new Facade(book, spec, Date.now(), seed)` or `Facade.restore(book, spec, journal)`; registers ListTools/CallTool on the low-level `Server`; maps outcomes per CONTRACT; after every successful non-readOnly call appends new journal entries (raw JSON text, split losslessly at top level; no JSON.parse round-trip so u64/f64 fields are byte-exact) to SQLite table `journal(seq, delta)`. Seed per call = `crypto.getRandomValues` u32, clock = `Date.now()`. |
| src/index.ts | Variant A (default, wrangler.jsonc). `POST /mcp/<workbook>` → `idFromName(workbook)` DO. DO builds a fresh `Server` + `WebStandardStreamableHTTPServerTransport({sessionIdGenerator: undefined, enableJsonResponse: true})` per request; the Facade lives in DO memory, constructed lazily on first request (per lead's advice, never at global scope). Adds `server-timing: do;dur=`. Spike-only `/admin/<wb>/stats` and `/admin/<wb>/evict` (gated by var ADMIN_ENABLED=1). |
| src/agent.ts + wrangler.agent.jsonc | Variant B: `class FacadeAgent extends McpAgent` with `server = new Server(...)`, same FacadeHost, `FacadeAgent.serve("/mcp")`. |
| scripts/prepare.mjs | Copies pkg (js, wasm, d.ts, snippets/) from `FACADE_PKG` (default ~/.capy/work/m6/pkg) and facade/demo/dcf/{book.json,app.facade.json} → src/generated/ (book/spec as .txt so wrangler bundles them as Text modules, byte-exact). Fails if no wasm unless `--stub`. |
| stub/ | JS stand-in for the contract used before the real pkg existed (`--stub`). |
| client.mjs | Scripted client (SDK Client + StreamableHTTPClientTransport). Phases: `full` (asserts + latency + evict/restore), `verify` (after restart), `session-scope`. Writes out/transcript-*.md, out/tools-list.json, out/measure-*.json. |
| run-demo.sh | prepare → wrangler dev (timed) → client full → inspector CLI → kill + restart wrangler → client verify → dry-run bundle + sizes. |
| scripts/coldstart.mjs, scripts/bench-node.mjs, scripts/sizes.mjs | cold/warm DO timing, same wasm in plain Node as a reference, raw/gzip/brotli sizes. |

## Reproduce

```sh
cd /workspace/chiselkit-sheet/facade/worker
npm ci                                   # wrangler 4.173.1, workerd 1.20261208.1, @modelcontextprotocol/sdk 1.32.2, inspector 2.18.0, agents 0.36.0
# (npm needs install scripts approved for workerd + esbuild; package.json "allowScripts" already records that)
./run-demo.sh 60                          # exit 0 == all assertions pass; artifacts in out/
npx tsc -p .                              # typecheck (clean)
# variant B
npx wrangler dev -c wrangler.agent.jsonc --port 8790 &   # (I ran it as a detached process)
node client.mjs --url http://127.0.0.1:8790/mcp --wb agent1 --noadmin --n 60 --out out/agent
node client.mjs --url http://127.0.0.1:8790/mcp --wb agent-ss --phase session-scope --out out/agent
# cold vs warm DO with wrangler dev on :8787
node scripts/coldstart.mjs http://127.0.0.1:8787 30
node scripts/bench-node.mjs 60            # wasm in Node, no workerd/MCP
npx wrangler deploy --dry-run --outdir dist            # bundle
npx wrangler deploy --dry-run --minify --outdir dist-min
npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8787/mcp/<wb> --transport http --method tools/list
```

## Measurements (this cloud machine, local wrangler dev; numbers vary ~±50% run to run)

Sizes (scripts/sizes.mjs; brotli q11, gzip -9):

| artifact | raw | gzip | brotli |
|---|---|---|---|
| engine_facade_wasm_bg.wasm (lead pkg, no wasm-opt) | 3,141,687 | 894,377 | 591,800 |
| same after `wasm-opt -Oz` (binaryen npm, 2 min) | 2,477,071 | 840,069 | 584,064 |
| worker JS bundle dist/index.js (SDK + ajv + zod pulled in by SDK) | 689,446 | 135,919 | 113,215 |
| worker JS bundle, `--minify` | 319,591 | 94,650 | 82,281 |
| variant B (McpAgent) JS bundle | 3,530,960 | 679,003 | 491,851 |
| wasm-bindgen glue js | 14,302 | 3,307 | 2,965 |
| book.json / app.facade.json | 19,215 / 6,158 | 1,810 / 1,384 | 1,339 / 1,172 |

wrangler dry-run "Total Upload": 3766 KiB / gzip 1012 KiB (minified: 3405 / 971 KiB); McpAgent variant 6541 / 1547 KiB.
Fits the Workers 3 MiB (free) / 10 MiB (paid) compressed limits. wasm-opt barely helps compressed size (-1.3% brotli).

Cold start:
- `wrangler dev` process start → ready: 1.7–2.5 s (local tooling, not a production number).
- First DO ever in a fresh workerd process (tools/list via curl, includes wasm instantiate + first Facade load + JIT warm-up): 89–208 ms; scripts/coldstart.mjs firstDoInProcessMs 46–130 ms.
- Each further new workbook DO, first call (get_valuation; DO create + SQLite + `new Facade` load of the 19 KB book): p50 9.7–15.7 ms, p95 20–34 ms (3 runs × n=30) vs same DO second call p50 4.0–5.9 ms, p95 8.3–10.4 ms. So per-workbook load ≈ 5–10 ms once the isolate is warm.
- Restore after evict with 66 journal deltas: first call 29.6–36.4 ms client-side; after wrangler restart (fresh process + restore): connect 127 ms, first get_valuation 25.6 ms.
- Node reference (bench-node.mjs, cold V8): compile 9–19 ms, instantiate 0.4 ms, first load 84–153 ms, restore 60 deltas 13–19 ms, **restore 1000 deltas 191 ms** (journal ~116 B/delta; replay is linear → needs snapshot/compaction before long-lived workbooks).

Per-call latency, client round-trip over HTTP to wrangler dev (n=60 each, final run; earlier runs p50 4.7–11 ms):

| tool | p50 | p95 | max |
|---|---|---|---|
| get_valuation | 4.37 ms | 6.03 ms | 7.58 ms |
| set_discount_rate (incl. journal append to SQLite) | 5.51 ms | 7.57 ms | 10.67 ms |
| explain_valuation | 5.40 ms | 8.76 ms | 12.31 ms |
| McpAgent variant (same calls) | 6.3 / 6.9 / 7.4 ms | 8.7 / 9.5 / 10.5 ms | |

In-DO handler time (server-timing): p50 1–2 ms, p95 1–3 ms; workerd timers are coarse (1 ms, and frozen during pure compute in production), so treat as upper-bound-ish. Pure engine time in Node: get_valuation p50 0.05 ms, set_discount_rate 0.28 ms, explain_valuation 0.57 ms. Most of the ~5 ms is HTTP + MCP JSON-RPC + DO hop in local dev.

## tools/list (exact output, also out/tools-list.json; inspector CLI output is key-for-key identical)

```json
{
  "tools": [
    {
      "name": "set_growth_assumptions",
      "description": "Set the revenue growth path and optionally the terminal growth. Returns only the valuation KPIs that moved.",
      "inputSchema": {
        "type": "object",
        "properties": {
          "revenue_growth": {
            "type": "array",
            "items": {
              "type": "number",
              "minimum": -0.5,
              "maximum": 1
            },
            "minItems": 5,
            "maxItems": 5,
            "description": "Year-over-year revenue growth per forecast year, as a ratio (0.08 = 8%). Unit: ratio. Order: FY2027, FY2028, FY2029, FY2030, FY2031."
          },
          "terminal_growth": {
            "type": "number",
            "minimum": -0.02,
            "maximum": 0.05,
            "description": "Perpetual growth after FY2031. Unit: ratio."
          }
        },
        "additionalProperties": false,
        "minProperties": 1
      },
      "outputSchema": {
        "type": "object",
        "properties": {
          "tx_id": {
            "type": "integer"
          },
          "applied": {
            "type": "object"
          },
          "moved": {
            "type": "object",
            "description": "Declared outputs whose value moved: before, after, delta, unit."
          }
        },
        "required": [
          "tx_id",
          "applied",
          "moved"
        ]
      },
      "annotations": {
        "readOnlyHint": false,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
      }
    },
    {
      "name": "set_margin_assumptions",
      "description": "Set the EBIT margin path and optionally the tax rate. Returns only the valuation KPIs that moved.",
      "inputSchema": {
        "type": "object",
        "properties": {
          "ebit_margin": {
            "type": "array",
            "items": {
              "type": "number",
              "minimum": -1,
              "maximum": 0.8
            },
            "minItems": 5,
            "maxItems": 5,
            "description": "EBIT as a share of revenue per forecast year. Unit: ratio. Order: FY2027, FY2028, FY2029, FY2030, FY2031."
          },
          "tax_rate": {
            "type": "number",
            "minimum": 0,
            "maximum": 0.6,
            "description": "Cash tax rate on EBIT. Unit: ratio."
          }
        },
        "additionalProperties": false,
        "minProperties": 1
      },
      "outputSchema": {
        "type": "object",
        "properties": {
          "tx_id": {
            "type": "integer"
          },
          "applied": {
            "type": "object"
          },
          "moved": {
            "type": "object",
            "description": "Declared outputs whose value moved: before, after, delta, unit."
          }
        },
        "required": [
          "tx_id",
          "applied",
          "moved"
        ]
      },
      "annotations": {
        "readOnlyHint": false,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
      }
    },
    {
      "name": "set_discount_rate",
      "description": "Set the WACC. Accepts percent (9 = 9%). Returns only the valuation KPIs that moved.",
      "inputSchema": {
        "type": "object",
        "properties": {
          "wacc_percent": {
            "type": "number",
            "minimum": 2,
            "maximum": 30,
            "description": "Weighted average cost of capital. Unit: percent."
          }
        },
        "required": [
          "wacc_percent"
        ],
        "additionalProperties": false
      },
      "outputSchema": {
        "type": "object",
        "properties": {
          "tx_id": {
            "type": "integer"
          },
          "applied": {
            "type": "object"
          },
          "moved": {
            "type": "object",
            "description": "Declared outputs whose value moved: before, after, delta, unit."
          }
        },
        "required": [
          "tx_id",
          "applied",
          "moved"
        ]
      },
      "annotations": {
        "readOnlyHint": false,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
      }
    },
    {
      "name": "get_valuation",
      "description": "Read the current valuation KPIs and the assumptions that drive them.",
      "inputSchema": {
        "type": "object",
        "properties": {},
        "additionalProperties": false
      },
      "outputSchema": {
        "type": "object",
        "properties": {
          "kpis": {
            "type": "object"
          },
          "inputs": {
            "type": "object"
          }
        },
        "required": [
          "kpis"
        ]
      },
      "annotations": {
        "readOnlyHint": true,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
      }
    },
    {
      "name": "explain_valuation",
      "description": "Explain one KPI: the declared assumptions it depends on, the intermediate KPIs on its path, and any hard-coded constants found in its formulas.",
      "inputSchema": {
        "type": "object",
        "properties": {
          "kpi": {
            "type": "string",
            "enum": [
              "enterprise_value",
              "equity_value",
              "value_per_share",
              "pv_terminal_value",
              "implied_exit_multiple"
            ],
            "description": "The KPI to explain."
          }
        },
        "required": [
          "kpi"
        ],
        "additionalProperties": false
      },
      "outputSchema": {
        "type": "object",
        "properties": {
          "kpi": {
            "type": "string"
          },
          "value": {},
          "drivers": {
            "type": "array"
          },
          "via": {
            "type": "array"
          },
          "constants": {
            "type": "array"
          }
        },
        "required": [
          "kpi",
          "value",
          "drivers"
        ]
      },
      "annotations": {
        "readOnlyHint": true,
        "destructiveHint": false,
        "idempotentHint": true,
        "openWorldHint": false
      }
    }
  ]
}
```

Inspector CLI: `npx @modelcontextprotocol/inspector --cli <url> --transport http --method tools/list` → exit 0, same JSON.
`--method tools/call --tool-name set_cell ...` → exit 5, `{"error":{"code":"tool_not_found","message":"Tool 'set_cell' not found on server."}}` (the inspector refuses client-side after listing). The server-side rejection is shown by curl:
```
$ curl -s -X POST http://127.0.0.1:8787/mcp/curl-demo -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"set_cell","arguments":{"sheet":"Assumptions","cell":"C12","value":0.5}}}'
{"jsonrpc":"2.0","id":7,"error":{"code":-32602,"message":"Unknown tool: set_cell"}}
$ ... {"name":"set_discount_rate","arguments":{"wacc_percent":95}}
{"result":{"content":[{"type":"text","text":"invalid_params: 'wacc_percent' = 95 is above the maximum 30"}],"isError":true},"jsonrpc":"2.0","id":8}
```

## McpAgent vs plain DO: session scoping (client.mjs --phase session-scope)

Session A sets WACC=12, then a second client connects and reads get_valuation:
- McpAgent: session ids c42e…f114 vs 3404…8103, `second session sees first session's WACC=12 state: false` → workbook state is per MCP session.
- Plain DO (/mcp/plain-ss): no session ids (stateless), `... state: true` → state is per workbook, as M6 wants.

## Problems hit

1. Cloudflare docs (agents 0.36) mark `McpAgent` deprecated in favour of stateless `createMcpHandler` + `@modelcontextprotocol/server` v2 (2.3.x/2.4.0). The brief asked for `@modelcontextprotocol/sdk` (v1 latest = 1.32.2), so I used v1's `WebStandardStreamableHTTPServerTransport` in stateless mode, which is the same model (state in a DO, not in the MCP session). Migrating to SDK v2 later is probably a small change in core.ts's `newServer`; not tried.
2. npm 12 blocks install scripts: workerd/esbuild postinstall had to be approved (`npm install-scripts approve workerd esbuild`), now in package.json allowScripts.
3. wasm-bindgen output imports `./snippets/engine-base-*/inline0.js` (Intl timezone helpers); prepare.mjs must copy `snippets/`. Works on workerd (Intl.DateTimeFormat with timeZone is available).
4. `McpError` prefixes its message ("MCP error -32602: Unknown tool: X"); to keep the wire message exactly `Unknown tool: X` the host throws a plain Error with `code = -32602`. (The SDK *client* re-wraps into McpError, so client-side `e.message` still shows the prefix.)
5. The SDK v1 `Server` statically imports ajv (+ ajv-formats, zod v4) even when no validation runs: ~70% of the 689 KB JS bundle. Use `--minify` (320 KB) or SDK v2 to trim. No runtime `eval` problem was hit since we never compile schemas server-side.
6. Journal persistence: `facade.journal()` returns the full RowDelta[] every time, so the host re-reads O(n) text per mutation to append the tail. Fine for the demo (66 deltas), not for long sessions; an engine-side `journal_since(n)` (or returning the new delta in the CallOutcome) plus periodic snapshot would fix both this and the linear restore (191 ms at 1000 deltas in Node).
7. Facade load is ~80–150 ms in cold V8 (Node); in workerd the first DO per isolate pays 50–200 ms, later DOs ~5–10 ms. Lazy construction inside the DO (done) keeps it off the Worker global scope / startup CPU limit.
8. The output-schema path is real: the SDK client validates `structuredContent` against each tool's `outputSchema` (ajv in Node) and all calls passed.

## What a later builder can reuse

facade/worker/src/core.ts (host, outcome mapping, lossless journal append), src/index.ts (routing + DO + transport), client.mjs (acceptance assertions; generic over the schema with known-arg overrides), run-demo.sh, scripts/*. Drop src/agent.ts, wrangler.agent.jsonc, stub/ and the agents/zod deps if variant B is not wanted. Admin endpoints must not ship.

## Demo session transcript (out/transcript-full.md, run demo-1796931034, real wasm)

### MCP session transcript (full) workbook=demo-1796931034 url=http://127.0.0.1:8787/mcp/demo-1796931034 at 2026-12-10T19:30:38.630Z

connected: server={"name":"chiselkit-facade","version":"0.0.1"} caps={"tools":{"listChanged":false}} (69.92 ms, first contact incl. DO cold start)

→ tools/list (46.3 ms)
← 5 tools: set_growth_assumptions, set_margin_assumptions, set_discount_rate, get_valuation, explain_valuation
  PASS tool set is exactly the 5 domain tools: explain_valuation,get_valuation,set_discount_rate,set_growth_assumptions,set_margin_assumptions
  PASS raw tool set_cell absent from tools/list
  PASS raw tool apply_batch absent from tools/list
  PASS raw tool get_cell absent from tools/list
  PASS raw tool cell_value absent from tools/list
  PASS every tool has an object inputSchema

## Domain tools

→ tools/call get_valuation {}
← (11.4 ms, do;dur=4.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=2827.2, equity_value=2577.2, value_per_share=25.7718, pv_explicit_fcf=660.7, pv_terminal_value=2166.4, terminal_value_share=0.7663, implied_exit_multiple=10.7184"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 2827.179587692309,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2577.179587692309,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 25.77179587692309,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 660.7352075095396,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2166.4443801827692,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7662917451774381,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 10.718428396999823,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.18,
     0.19,
     0.2,
     0.21,
     0.21
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.12,
     0.1,
     0.08,
     0.06,
     0.05
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.25,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.025,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.09,
    "unit": "ratio"
   }
  }
 }
}
```
  PASS get_valuation ok with structuredContent

→ tools/call set_growth_assumptions {"revenue_growth":[0.11,0.09,0.07,0.05,0.04],"terminal_growth":0.02}
← (20.0 ms, do;dur=3.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 2: enterprise_value 2827.2 -> 2569.9; equity_value 2577.2 -> 2319.9; fcf [5 values] -> [5 values]; implied_exit_multiple 10.7184 -> 9.9678; pv_explicit_fcf 660.7 -> 646.6; pv_terminal_value 2166.4 -> 1923.3; terminal_value_share 0.7663 -> 0.7484; value_per_share 25.7718 -> 23.1986"
  }
 ],
 "structuredContent": {
  "tx_id": 2,
  "applied": {
   "revenue_growth": [
    0.11,
    0.09,
    0.07,
    0.05,
    0.04
   ],
   "terminal_growth": 0.02
  },
  "moved": {
   "enterprise_value": {
    "before": 2827.179587692309,
    "after": 2569.8624818440358,
    "delta": -257.31710584827306,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2577.179587692309,
    "after": 2319.8624818440358,
    "delta": -257.31710584827306,
    "unit": "USD_m"
   },
   "fcf": {
    "before": [
     128,
     152.04000000000002,
     176.42239999999995,
     200.04969600000007,
     211.38274080000005
    ],
    "after": [
     127.75,
     150.32175,
     172.77372000000005,
     194.02712587500002,
     203.08280391000002
    ],
    "unit": "USD_m",
    "labels": [
     "FY2027",
     "FY2028",
     "FY2029",
     "FY2030",
     "FY2031"
    ]
   },
   "implied_exit_multiple": {
    "before": 10.718428396999823,
    "after": 9.967817896389327,
    "delta": -0.7506105006104953,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 660.7352075095396,
    "after": 646.5812526418505,
    "delta": -14.153954867689094,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2166.4443801827692,
    "after": 1923.2812292021852,
    "delta": -243.16315098058408,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7662917451774381,
    "after": 0.7483985010054357,
    "delta": -0.017893244172002443,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 25.77179587692309,
    "after": 23.198624818440358,
    "delta": -2.573171058482732,
    "unit": "USD"
   }
  }
 }
}
```
  PASS set_growth_assumptions ok

→ tools/call set_margin_assumptions {"ebit_margin":[0.19,0.2,0.21,0.22,0.22],"tax_rate":0.24}
← (9.8 ms, do;dur=2.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 3: enterprise_value 2569.9 -> 2746.8; equity_value 2319.9 -> 2496.8; fcf [5 values] -> [5 values]; implied_exit_multiple 9.9678 -> 10.1572; pv_explicit_fcf 646.6 -> 693.7; pv_terminal_value 1923.3 -> 2053.1; terminal_value_share 0.7484 -> 0.7475; value_per_share 23.1986 -> 24.9683"
  }
 ],
 "structuredContent": {
  "tx_id": 3,
  "applied": {
   "ebit_margin": [
    0.19,
    0.2,
    0.21,
    0.22,
    0.22
   ],
   "tax_rate": 0.24
  },
  "moved": {
   "enterprise_value": {
    "before": 2569.8624818440358,
    "after": 2746.82587895715,
    "delta": 176.9633971131143,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2319.8624818440358,
    "after": 2496.82587895715,
    "delta": 176.9633971131143,
    "unit": "USD_m"
   },
   "fcf": {
    "before": [
     127.75,
     150.32175,
     172.77372000000005,
     194.02712587500002,
     203.08280391000002
    ],
    "after": [
     138.184,
     161.81580000000002,
     185.2018128,
     207.21255558000001,
     216.7956508032
    ],
    "unit": "USD_m",
    "labels": [
     "FY2027",
     "FY2028",
     "FY2029",
     "FY2030",
     "FY2031"
    ]
   },
   "implied_exit_multiple": {
    "before": 9.967817896389327,
    "after": 10.157202797202798,
    "delta": 0.18938490081347048,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 646.5812526418505,
    "after": 693.6781099946462,
    "delta": 47.09685735279572,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 1923.2812292021852,
    "after": 2053.147768962504,
    "delta": 129.8665397603188,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7483985010054357,
    "after": 0.7474619285813612,
    "delta": -0.0009365724240745221,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 23.198624818440358,
    "after": 24.9682587895715,
    "delta": 1.7696339711311424,
    "unit": "USD"
   }
  }
 }
}
```
  PASS set_margin_assumptions ok

→ tools/call set_discount_rate {"wacc_percent":8.5}
← (11.0 ms, do;dur=4.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 4: enterprise_value 2746.8 -> 2966.0; equity_value 2496.8 -> 2716.0; implied_exit_multiple 10.1572 -> 10.9385; pv_explicit_fcf 693.7 -> 703.5; pv_terminal_value 2053.1 -> 2262.5; terminal_value_share 0.7475 -> 0.7628; value_per_share 24.9683 -> 27.1601"
  }
 ],
 "structuredContent": {
  "tx_id": 4,
  "applied": {
   "wacc_percent": 8.5
  },
  "moved": {
   "enterprise_value": {
    "before": 2746.82587895715,
    "after": 2966.0085482617096,
    "delta": 219.18266930455957,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2496.82587895715,
    "after": 2716.0085482617096,
    "delta": 219.18266930455957,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 10.157202797202798,
    "after": 10.93852608929532,
    "delta": 0.781323292092523,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 693.6781099946462,
    "after": 703.5080180676134,
    "delta": 9.829908072967214,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2053.147768962504,
    "after": 2262.5005301940964,
    "delta": 209.35276123159247,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7474619285813612,
    "after": 0.7628098481105462,
    "delta": 0.015347919529185017,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 24.9682587895715,
    "after": 27.160085482617095,
    "delta": 2.191826693045595,
    "unit": "USD"
   }
  }
 }
}
```
  PASS set_discount_rate ok

→ tools/call explain_valuation {"kpi":"value_per_share"}
← (10.0 ms, do;dur=4.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "value_per_share = 27.1601 depends on 5 declared input(s) via enterprise_value, equity_value, fcf, pv_explicit_fcf, pv_terminal_value and 11 undeclared constant(s)"
  }
 ],
 "structuredContent": {
  "kpi": "value_per_share",
  "value": 27.160085482617095,
  "unit": "USD",
  "drivers": [
   {
    "input": "ebit_margin",
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio",
    "cells_used": 5,
    "settable": [
     "set_margin_assumptions"
    ]
   },
   {
    "input": "revenue_growth",
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio",
    "cells_used": 5,
    "settable": [
     "set_growth_assumptions"
    ]
   },
   {
    "input": "tax_rate",
    "value": 0.24,
    "unit": "ratio",
    "cells_used": 1,
    "settable": [
     "set_margin_assumptions"
    ]
   },
   {
    "input": "terminal_growth",
    "value": 0.02,
    "unit": "ratio",
    "cells_used": 1,
    "settable": [
     "set_growth_assumptions"
    ]
   },
   {
    "input": "wacc",
    "value": 0.085,
    "unit": "ratio",
    "cells_used": 1,
    "settable": [
     "set_discount_rate"
    ]
   }
  ],
  "via": [
   "enterprise_value",
   "equity_value",
   "fcf",
   "pv_explicit_fcf",
   "pv_terminal_value"
  ],
  "constants": [
   {
    "ref": "Assumptions!C17",
    "value": 100,
    "label": "Diluted shares (m)",
    "authored": "100"
   },
   {
    "ref": "Assumptions!C16",
    "value": 250,
    "label": "Net debt",
    "authored": "250"
   },
   {
    "ref": "Assumptions!C4",
    "value": 2027,
    "label": "Fiscal year",
    "authored": "2027"
   },
   {
    "ref": "Assumptions!C8",
    "value": 0.04,
    "label": "D&A % revenue",
    "authored": "0.04"
   },
   {
    "ref": "Assumptions!C9",
    "value": 0.05,
    "label": "Capex % revenue",
    "authored": "0.05"
   },
   {
    "ref": "Assumptions!C15",
    "value": 1000,
    "label": "Base revenue FY2026",
    "authored": "1000"
   },
   {
    "ref": "Assumptions!C10",
    "value": 0.1,
    "label": "NWC % incremental revenue",
    "authored": "0.1"
   },
   {
    "ref": "Assumptions!G4",
    "value": 2031,
    "label": "Fiscal year",
    "authored": "2031"
   },
   {
    "ref": "Assumptions!D4",
    "value": 2028,
    "label": "Fiscal year",
    "authored": "2028"
   },
   {
    "ref": "Assumptions!E4",
    "value": 2029,
    "label": "Fiscal year",
    "authored": "2029"
   },
   {
    "ref": "Assum …[+6910 chars]
```
  PASS explain_valuation ok

→ tools/call get_valuation {}
← (7.5 ms, do;dur=1.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=2966.0, equity_value=2716.0, value_per_share=27.1601, pv_explicit_fcf=703.5, pv_terminal_value=2262.5, terminal_value_share=0.7628, implied_exit_multiple=10.9385"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 2966.0085482617096,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2716.0085482617096,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 27.160085482617095,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 703.5080180676134,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2262.5005301940964,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7628098481105462,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 10.93852608929532,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.085,
    "unit": "ratio"
   }
  }
 }
}
```
  PASS valuation changed after the updates

## Raw mutation must be impossible

→ tools/call set_cell {"sheet":"Assumptions","cell":"C12","value":0.5}
← (9.2 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: set_cell"
  PASS set_cell rejected with JSON-RPC -32602 Unknown tool

→ tools/call apply_batch {"edits":[{"op":"set","sheet_id":2,"row":12,"col":3,"input":"0.5"}]}
← (7.6 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: apply_batch"
  PASS apply_batch rejected with JSON-RPC -32602 Unknown tool

→ tools/call get_cell {"ref":"Assumptions!C12"}
← (6.3 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: get_cell"
  PASS get_cell rejected with JSON-RPC -32602 Unknown tool

→ tools/call cell_value {"ref":"Valuation!C10"}
← (6.8 ms) JSON-RPC error code=-32602 message="MCP error -32602: Unknown tool: cell_value"
  PASS cell_value rejected with JSON-RPC -32602 Unknown tool

→ tools/call set_discount_rate {"wacc_percent":9,"ref":"Assumptions!C12","cell":"C12","formula":"=1"}
← (5.8 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: unknown parameter 'ref'; expected one of [\"wacc_percent\"]"
  }
 ]
}
```
  PASS extra properties (ref/cell/formula) on a domain tool are rejected

## Validation

→ tools/call set_discount_rate {"wacc_percent":95}
← (7.2 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: 'wacc_percent' = 95 is above the maximum 30"
  }
 ]
}
```
  PASS set_discount_rate wacc_percent=95 (out of range) -> isError

→ tools/call set_discount_rate {"wacc_percent":0.5}
← (6.2 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: 'wacc_percent' = 0.5 is below the minimum 2"
  }
 ]
}
```
  PASS set_discount_rate wacc_percent=0.5 (out of range) -> isError

→ tools/call set_discount_rate {"wacc_percent":"nine"}
← (5.8 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: 'wacc_percent' must be a finite number"
  }
 ]
}
```
  PASS set_discount_rate wacc_percent="nine" -> isError

→ tools/call set_discount_rate {}
← (5.7 ms, do;dur=0.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "invalid_params: pass at least one parameter"
  }
 ]
}
```
  PASS set_discount_rate missing required -> isError

→ tools/call set_discount_rate {"wacc_percent":5.5}
← (7.2 ms, do;dur=3.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 5: enterprise_value 2966.0 -> 5601.4; equity_value 2716.0 -> 5351.4; implied_exit_multiple 10.9385 -> 20.3144; pv_explicit_fcf 703.5 -> 767.2; pv_terminal_value 2262.5 -> 4834.2; terminal_value_share 0.7628 -> 0.8630; value_per_share 27.1601 -> 53.5138"
  }
 ],
 "structuredContent": {
  "tx_id": 5,
  "applied": {
   "wacc_percent": 5.5
  },
  "moved": {
   "enterprise_value": {
    "before": 2966.0085482617096,
    "after": 5601.380564280134,
    "delta": 2635.372016018425,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2716.0085482617096,
    "after": 5351.380564280134,
    "delta": 2635.372016018425,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 10.93852608929532,
    "after": 20.314405594405592,
    "delta": 9.375879505110271,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 703.5080180676134,
    "after": 767.2275300889555,
    "delta": 63.7195120213421,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2262.5005301940964,
    "after": 4834.153034191178,
    "delta": 2571.652503997082,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7628098481105462,
    "after": 0.8630288513189861,
    "delta": 0.1002190032084399,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 27.160085482617095,
    "after": 53.513805642801344,
    "delta": 26.35372016018425,
    "unit": "USD"
   }
  }
 }
}
```

→ tools/call set_growth_assumptions {"terminal_growth":0.05}
← (4.8 ms, do;dur=1.000) isError=true
```json
{
 "content": [
  {
   "type": "text",
   "text": "constraint_violation: WACC must exceed terminal growth by at least 1 point. (wacc = 0.055, terminal_growth = 0.05); nothing was changed"
  }
 ]
}
```
  PASS terminal_growth 0.05 with WACC 5.5% -> constraint_violation

→ tools/call get_valuation {}
← (5.0 ms, do;dur=1.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=5601.4, equity_value=5351.4, value_per_share=53.5138, pv_explicit_fcf=767.2, pv_terminal_value=4834.2, terminal_value_share=0.8630, implied_exit_multiple=20.3144"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 5601.380564280134,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 5351.380564280134,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 53.513805642801344,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 767.2275300889555,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 4834.153034191178,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.8630288513189861,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 20.314405594405592,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.055,
    "unit": "ratio"
   }
  }
 }
}
```

→ tools/call set_discount_rate {"wacc_percent":8.5}
← (5.6 ms, do;dur=2.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 6: enterprise_value 5601.4 -> 2966.0; equity_value 5351.4 -> 2716.0; implied_exit_multiple 20.3144 -> 10.9385; pv_explicit_fcf 767.2 -> 703.5; pv_terminal_value 4834.2 -> 2262.5; terminal_value_share 0.8630 -> 0.7628; value_per_share 53.5138 -> 27.1601"
  }
 ],
 "structuredContent": {
  "tx_id": 6,
  "applied": {
   "wacc_percent": 8.5
  },
  "moved": {
   "enterprise_value": {
    "before": 5601.380564280134,
    "after": 2966.0085482617096,
    "delta": -2635.372016018425,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 5351.380564280134,
    "after": 2716.0085482617096,
    "delta": -2635.372016018425,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 20.314405594405592,
    "after": 10.93852608929532,
    "delta": -9.375879505110271,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 767.2275300889555,
    "after": 703.5080180676134,
    "delta": -63.7195120213421,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 4834.153034191178,
    "after": 2262.5005301940964,
    "delta": -2571.652503997082,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.8630288513189861,
    "after": 0.7628098481105462,
    "delta": -0.1002190032084399,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 53.513805642801344,
    "after": 27.160085482617095,
    "delta": -26.35372016018425,
    "unit": "USD"
   }
  }
 }
}
```

→ tools/call get_valuation {}
← (4.8 ms, do;dur=1.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=2966.0, equity_value=2716.0, value_per_share=27.1601, pv_explicit_fcf=703.5, pv_terminal_value=2262.5, terminal_value_share=0.7628, implied_exit_multiple=10.9385"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 2966.0085482617096,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2716.0085482617096,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 27.160085482617095,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 703.5080180676134,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2262.5005301940964,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7628098481105462,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 10.93852608929532,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.085,
    "unit": "ratio"
   }
  }
 }
}
```
  PASS valuation moved after WACC 5.5 -> 8.5 (rejected constraint left state unchanged before)

## Latency (60 calls each)
client round-trip ms: {"get_valuation":{"n":60,"p50":4.37,"p95":6.03,"max":7.58,"mean":4.5},"set_discount_rate":{"n":60,"p50":5.51,"p95":7.57,"max":10.67,"mean":5.75},"explain_valuation":{"n":60,"p50":5.4,"p95":8.76,"max":12.31,"mean":5.87}}
in-DO handler ms (server-timing): {"get_valuation":{"n":60,"p50":1,"p95":1,"max":2,"mean":0.65},"set_discount_rate":{"n":60,"p50":1,"p95":3,"max":5,"mean":1.48},"explain_valuation":{"n":60,"p50":2,"p95":3,"max":7,"mean":1.82}}

→ tools/call set_discount_rate {"wacc_percent":8.25}
← (4.7 ms, do;dur=0.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "tx 67: enterprise_value 2746.8 -> 3088.8; equity_value 2496.8 -> 2838.8; implied_exit_multiple 10.1572 -> 11.3761; pv_explicit_fcf 693.7 -> 708.5; pv_terminal_value 2053.1 -> 2380.3; terminal_value_share 0.7475 -> 0.7706; value_per_share 24.9683 -> 28.3880"
  }
 ],
 "structuredContent": {
  "tx_id": 67,
  "applied": {
   "wacc_percent": 8.25
  },
  "moved": {
   "enterprise_value": {
    "before": 2746.82587895715,
    "after": 3088.800565838983,
    "delta": 341.9746868818329,
    "unit": "USD_m"
   },
   "equity_value": {
    "before": 2496.82587895715,
    "after": 2838.800565838983,
    "delta": 341.9746868818329,
    "unit": "USD_m"
   },
   "implied_exit_multiple": {
    "before": 10.157202797202798,
    "after": 11.376067132867133,
    "delta": 1.2188643356643354,
    "unit": "x"
   },
   "pv_explicit_fcf": {
    "before": 693.6781099946462,
    "after": 708.503316476749,
    "delta": 14.825206482102772,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "before": 2053.147768962504,
    "after": 2380.2972493622337,
    "delta": 327.1494803997298,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "before": 0.7474619285813612,
    "after": 0.7706218639323822,
    "delta": 0.02315993535102101,
    "unit": "ratio"
   },
   "value_per_share": {
    "before": 24.9682587895715,
    "after": 28.38800565838983,
    "delta": 3.4197468688183292,
    "unit": "USD"
   }
  }
 }
}
```

→ tools/call get_valuation {}
← (4.1 ms, do;dur=0.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=3088.8, equity_value=2838.8, value_per_share=28.3880, pv_explicit_fcf=708.5, pv_terminal_value=2380.3, terminal_value_share=0.7706, implied_exit_multiple=11.3761"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 3088.800565838983,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2838.800565838983,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 28.38800565838983,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 708.503316476749,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2380.2972493622337,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7706218639323822,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 11.376067132867133,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.0825,
    "unit": "ratio"
   }
  }
 }
}
```
saved expected state -> out/state-demo-1796931034.json

## Evict DO and restore from journal
stats before evict: {"wasmInitMs":0,"facadeLoadMs":4,"restored":false,"restoredDeltas":0,"calls":202,"startedAt":1796931038665,"build":{"stub":false,"pkg":"/home/user/.capy/work/m6/pkg","demo":"/workspace/chiselkit-sheet/facade/demo/dcf","at":"2026-12-10T19:30:34.533Z"},"coldStartMs":4,"journalRows":66}
evict: {"evicted":true,"error":"Error: evict requested"}

→ tools/call get_valuation {}
← (36.3 ms, do;dur=27.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=3088.8, equity_value=2838.8, value_per_share=28.3880, pv_explicit_fcf=708.5, pv_terminal_value=2380.3, terminal_value_share=0.7706, implied_exit_multiple=11.3761"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 3088.800565838983,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2838.800565838983,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 28.38800565838983,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 708.503316476749,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2380.2972493622337,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7706218639323822,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 11.376067132867133,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.0825,
    "unit": "ratio"
   }
  }
 }
}
```
stats after evict: {"wasmInitMs":0,"facadeLoadMs":26,"restored":true,"restoredDeltas":66,"calls":1,"startedAt":1796931039910,"build":{"stub":false,"pkg":"/home/user/.capy/work/m6/pkg","demo":"/workspace/chiselkit-sheet/facade/demo/dcf","at":"2026-12-10T19:30:34.533Z"},"coldStartMs":26,"journalRows":66}
  PASS DO restored from 66 journal rows
  PASS get_valuation after evict+restore equals pre-evict state

RESULT: ALL PASS (workbook demo-1796931034)


## Restart verification transcript (out/transcript-verify.md)

### MCP session transcript (verify) workbook=demo-1796931034 url=http://127.0.0.1:8787/mcp/demo-1796931034 at 2026-12-10T19:30:44.397Z


→ tools/call get_valuation {}
← (25.6 ms, do;dur=5.000) isError=false
```json
{
 "content": [
  {
   "type": "text",
   "text": "enterprise_value=3088.8, equity_value=2838.8, value_per_share=28.3880, pv_explicit_fcf=708.5, pv_terminal_value=2380.3, terminal_value_share=0.7706, implied_exit_multiple=11.3761"
  }
 ],
 "structuredContent": {
  "kpis": {
   "enterprise_value": {
    "value": 3088.800565838983,
    "unit": "USD_m"
   },
   "equity_value": {
    "value": 2838.800565838983,
    "unit": "USD_m"
   },
   "value_per_share": {
    "value": 28.38800565838983,
    "unit": "USD"
   },
   "pv_explicit_fcf": {
    "value": 708.503316476749,
    "unit": "USD_m"
   },
   "pv_terminal_value": {
    "value": 2380.2972493622337,
    "unit": "USD_m"
   },
   "terminal_value_share": {
    "value": 0.7706218639323822,
    "unit": "ratio"
   },
   "implied_exit_multiple": {
    "value": 11.376067132867133,
    "unit": "x"
   }
  },
  "inputs": {
   "ebit_margin": {
    "value": [
     0.19,
     0.2,
     0.21,
     0.22,
     0.22
    ],
    "unit": "ratio"
   },
   "revenue_growth": {
    "value": [
     0.11,
     0.09,
     0.07,
     0.05,
     0.04
    ],
    "unit": "ratio"
   },
   "tax_rate": {
    "value": 0.24,
    "unit": "ratio"
   },
   "terminal_growth": {
    "value": 0.02,
    "unit": "ratio"
   },
   "wacc": {
    "value": 0.0825,
    "unit": "ratio"
   }
  }
 }
}
```
connect after restart 126.6 ms; stats: {"wasmInitMs":0,"facadeLoadMs":41,"restored":true,"restoredDeltas":66,"calls":1,"startedAt":1796931044449,"build":{"stub":false,"pkg":"/home/user/.capy/work/m6/pkg","demo":"/workspace/chiselkit-sheet/facade/demo/dcf","at":"2026-12-10T19:30:34.533Z"},"coldStartMs":41,"journalRows":66}
  PASS DO restored from journal after wrangler restart (66 deltas)
  PASS get_valuation after wrangler restart equals saved state

RESULT: ALL PASS (workbook demo-1796931034)

