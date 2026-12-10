# Spike: M6 MCP facade generator (m6-facade, CHIS-23)

Branch `spike/m6-facade` from `8fe3b94` (main, M1+M2). Spike evidence only: nothing here counts toward a gate.
Commits: `a89a37a` spike(m6): facade runtime, wasm surface, native rmcp server and DCF demo; `27d6144` spike(m6): workerd MCP server (Worker + SQLite DO), journal_since, 10k bench; and the evidence and doc commit (see the end of this file).

## Verdict

M6 is feasible on the M2 API as it stands, and the risk is lower than the plan implies. A declarative `app.facade.json` compiles against a workbook into a runtime. That runtime has exactly the declared 3–8 MCP tools, each with a generated JSON Schema. Each update call is one `apply_batch`, and the reply carries only the declared KPIs that moved. Raw cell mutation is absent at three layers: the MCP tool list, runtime dispatch, and the WASM export table.

The 5-tool DCF demo runs end to end in two hosts:
- **Cloudflare workerd** (wrangler dev): a Worker routes to one SQLite Durable Object per workbook, which runs the MCP SDK `Server` over stateless Streamable HTTP.
- **Native**: an rmcp stdio server.

Both are driven by scripted clients and by the official MCP Inspector CLI. In both, `set_cell`, `apply_batch`, `get_cell` and `cell_value` fail with JSON-RPC `-32602 Unknown tool`.

**Recommended delivery shape.** Put the facade logic in Rust (`engine-facade`), compile it to one WASM, and host it in TypeScript on a Worker with a SQLite Durable Object keyed by workbook. Keep a thin native rmcp stdio binary for the "CLI" half of M6. Both hosts are under 200 lines because neither holds facade logic.

Gaps the M6 gate must close come from M3 and M4. The spike replaces each with a stand-in:
- **Lineage:** a text-scanning walker stands in for `trace_cell`. It costs 45 ms native on a 12k-formula book and is blind to names, INDIRECT and OFFSET.
- **Named ranges:** facade-local refs stand in for workbook defined names.
- **Literal detection:** a formula-text heuristic stands in for a typed "is this cell a literal input" read.
- **Reply budget:** the update reply is 312 o200k tokens for 7 moved KPIs at full float precision, above the M4-style 200-token budget unless the gate fixes a presentation precision.

## 1. `app.facade.json` schema (v0, as implemented)

```jsonc
{
  "$schema": "…optional…",
  "facade": "acme_dcf",               // ^[a-z][a-z0-9_]{0,63}$
  "version": "0.1.0",
  "title": "…", "description": "…",
  "pin": "fnv64:…",                    // optional: fingerprint of every authored input; load fails on mismatch
  "inputs": {                          // name -> literal cell or 1-D/2-D range the facade may write
    "revenue_growth": { "ref": "Assumptions!C5:G5", "type": "number|integer|text|boolean",
                        "unit": "ratio", "labels": ["FY2027", …], "minimum": -0.5, "maximum": 1.0,
                        "enum": ["…"] /* text only */, "description": "…" }
  },
  "outputs": {                         // name -> KPI cell or range (read-only)
    "value_per_share": { "ref": "Valuation!C10", "unit": "USD", "labels": […], "description": "…" }
  },
  "constraints": [                     // cross-input pre-checks, evaluated on proposed values BEFORE the batch
    { "left": "wacc", "op": ">", "right": "terminal_growth", "margin": 0.01, "message": "…" } ],
  "guards": { "outputs_must_not_error": ["enterprise_value"] },  // post-check -> compensating batch
  "tools": [                           // 3..8
    { "name": "set_discount_rate", "kind": "update", "description": "…", "title": "…",
      "params": { "wacc_percent": { "input": "wacc", "scale": 0.01, "unit": "percent",
                                    "minimum": 2, "maximum": 30, "required": true, "description": "…" } },
      "returns": ["enterprise_value", "…"] },                // optional filter on reported moved KPIs
    { "name": "get_valuation", "kind": "read", "returns": ["…"], "include_inputs": true },
    { "name": "explain_valuation", "kind": "explain", "targets": ["value_per_share", "…"],
      "trace": { "expose_cells": true, "max_cells": 200 } }
  ]
}
```

The full demo is at `facade/demo/dcf/app.facade.json` and the generated tool list at `facade/evidence/tools-list.json`.

**Compile-time checks** (`FacadeRuntime::compile`): all of these fail the load with a message; `spec_errors_are_caught_at_compile_time` tests three of them.
- Tool count is 3–8. Facade, input, output, tool and parameter names are identifiers. Unknown JSON keys are rejected (`deny_unknown_fields`).
- Every ref names its sheet and resolves. Labels count equals the range size.
- **Inputs bind only literal cells.** A formula cell is rejected, so a facade cannot overwrite logic. Inputs do not overlap each other, and outputs do not overlap inputs.
- Each update tool binds at least one parameter, and no input twice. Constraint operands are scalar numbers. Guards, returns and targets name declared outputs.
- `pin` matches when present.

**Generated schemas**:
- Scalar inputs become `number`/`integer`/`boolean`/`string`, with min/max taken from the input or overridden per parameter (in parameter units when a scale is set).
- Ranges become fixed-length arrays (`minItems == maxItems == len`), with label order in the description.
- Every input schema has `additionalProperties: false`. All-optional update tools get `minProperties: 1`.
- Every tool has an `outputSchema`, and the SDK client validated `structuredContent` against it on every call.
- MCP annotations: `readOnlyHint` for read and explain tools; `idempotentHint` and `openWorldHint: false` for all.
- The Inspector `--strict` portability check reports 0 errors. An early version warned once on a bare `{}` schema and once on a `type` array. Both are fixed with an `anyOf`. Lesson: generated schemas need a portability lint, because Gemini-style single-`type` dialects reject unions.

## 2. Runtime (over M2 `apply_batch` + `MutationDiff`)

`crates/engine-facade/src/lib.rs`, about 600 lines. `FacadeRuntime` owns `engine_core::Workbook` privately and has no accessor. Its public surface is `load`, `restore`, `tools`/`tools_json`, `call`/`call_json`, `journal_json`, `journal_since(n)` and `fingerprint`.

- **update**:
  1. Validate arguments strictly: no unknown keys, finite numbers, integer-ness, per-parameter and per-input bounds, exact array length, enum.
  2. Convert units with one correctly rounded operation. `9` percent becomes `9/100`, not `9*0.01`, because the latter is 0.09000000000000001.
  3. Check constraints on the proposed values. A failure returns `constraint_violation` and creates no transaction.
  4. Build **one** `apply_batch` of `Set` ops on the declared input cells only. Numbers use Rust's shortest round-trip text. Text is always `'`-prefixed, so formula injection is impossible. Booleans are `TRUE`/`FALSE`.
  5. Map `changed_inputs ∪ recomputed_dependents` onto declared output cells and return only outputs with at least one moved cell: `{tx_id, applied, moved:{kpi:{before,after,delta,unit,labels}}}` plus a one-line text summary.
  6. Guard: if a guarded output becomes an error, commit a compensating batch that restores the prior authored inputs, and report both transaction IDs. M2 has no reject-on-post-state, so that undo costs one extra transaction.
- **read**: declared outputs (and optionally inputs) with units. Reads never evaluate.
- **explain**: walks lineage from a declared KPI. It returns:
  - `drivers`: the declared inputs reached, their values, and which tools can set them.
  - `via`: intermediate declared KPIs on the path.
  - `constants`: hard-coded numeric leaves that are **not** declared inputs, with the row label. In the demo these are net debt, shares, D&A %, capex %, NWC %, base revenue and fiscal years. This is a useful audit signal and overlaps M3's integrity checks.
  - Optionally `cells` (ref, formula, value; read-only coordinates, capped).
- **Outcome contract** (`~/.capy/work/m6/CONTRACT.md`, mirrored by both hosts):
  - `{"ok":true,"structured","text"}` maps to `CallToolResult{structuredContent, content:[text]}`.
  - `unknown_tool` maps to JSON-RPC `-32602 "Unknown tool: X"`, per the MCP spec.
  - `invalid_params`, `constraint_violation` and `engine` map to `isError: true`.
- **Persistence**: `journal_json()` / `journal_since(n)` return the M2 `RowDelta`s committed since load. `restore(book, facade, journal)` replays them and checks that each `tx_id` matches.

**How "raw mutation is impossible" was shown**:
1. **MCP:** `tools/list` is exactly the declared five, checked by the SDK client, the Inspector CLI (key-for-key identical) and curl. The raw names return -32602.
2. **Runtime:** dispatch only looks up declared tools. Arguments that smuggle `sheet`/`row`/`cell`/`ref`/formula fields fail `additionalProperties`. A string such as `"=Assumptions!C16*0"` in a number slot fails the type check.
3. **WASM:** the export table is only `facade_new`, `facade_restore`, `facade_tools`, `facade_call`, `facade_journal` (plus `journalSince`) and wasm-bindgen allocator glue. There is no `apply_batch` or cell access, so a host bug cannot reach cells.
4. **Native:** the only type is `FacadeRuntime`, with no workbook accessor.

## 3. Delivery shape: decision and why

| Option | Verdict |
|---|---|
| **Rust core → WASM, TS MCP host on Worker + SQLite DO (per workbook)** | **Primary.** Runs on Cloudflare today. One DO per workbook serializes calls, which gives per-workbook linearizable transactions for free. DO SQLite holds the M2 RowDelta journal. State survived `ctx.abort()` eviction and a full wrangler restart (66 deltas replayed, identical valuation). |
| `McpAgent` (agents SDK) | Works, and the same assertions pass. **Rejected**: Cloudflare marks it deprecated and feature-frozen. It keys a DO per MCP *session*: tested, a second client did not see the first client's WACC change. Its bundle is 3.5 MB vs 0.69 MB. |
| Native rmcp 3.13 server (stdio) | **Secondary**, for the M6 "CLI" and desktop agents. 10 MB stripped binary, 10 ms to the first `tools/list`. It cannot run in Workers. |
| rmcp compiled to wasm32 inside the Worker | Not pursued. rmcp's transports assume tokio. The TS SDK is the maintained Workers path, and putting the protocol in TS costs nothing because all facade logic sits below the WASM line. |

The workerd host is `facade/worker/src/{index,core}.ts` (about 160 lines):
- `POST /mcp/<workbook>` → `idFromName(workbook)`.
- The DO lazily runs `initSync` and builds the `Facade`. The 50–200 ms first load stays off Worker global scope.
- Each request gets a fresh SDK 1.32.2 low-level `Server` with a `WebStandardStreamableHTTPServerTransport` (stateless, JSON responses). Schemas pass through unchanged.
- Journal rows are appended to SQLite after each successful update.

The host passes clock (`Date.now()`) and seed (`crypto.getRandomValues`) explicitly. The only JS the engine imports is the wasm-bindgen `snippets/` Intl timezone helper, which works on workerd.

## 4. Demo

`facade/demo/dcf/gen_book.py` generates the book as an M2 `Edit` list: a 5-year unlevered DCF of 169 ops and 104 formulas.
- **Sheets:** Assumptions, Model (revenue → EBIT → NOPAT → D&A → capex → ΔNWC → FCF → discount factors → PV), and Valuation (Gordon TV, EV, equity value, per share, TV share, exit multiple, and a 5×5 WACC × g sensitivity grid).
- **Scale variant:** `gen_book.py out.json 2000` adds a 2,000-line revenue build-up sheet (14,177 ops, 12,104 formulas) with the same valuation up to float reassociation.

| Tool | Kind | Binds |
|---|---|---|
| set_growth_assumptions | update | revenue_growth[5] (Assumptions!C5:G5), terminal_growth (C13) |
| set_margin_assumptions | update | ebit_margin[5] (C6:G6), tax_rate (C7) |
| set_discount_rate | update | wacc via `wacc_percent`, scale 0.01 (C12) |
| get_valuation | read | 7 KPIs + all inputs |
| explain_valuation | explain | kpi ∈ {enterprise_value, equity_value, value_per_share, pv_terminal_value, implied_exit_multiple} |

Example (native stdio): `set_discount_rate {"wacc_percent":10}` returns `tx 2`, and value_per_share moves 25.7718 → 21.8623. `moved` lists 7 KPIs, and `fcf` is correctly absent because FCF does not depend on WACC. `explain_valuation {"kpi":"value_per_share"}` returns 5 drivers, 67 formula cells and 11 undeclared constants. Full transcripts:
- `facade/evidence/native-stdio-transcript.txt`
- `facade/evidence/workerd-transcript.md`
- `facade/evidence/workerd-restart-transcript.md`
- `facade/evidence/workerd-notes.md`

To reproduce:
```sh
cargo test -p engine-facade                                    # 8 tests: surface, moved-only, validation, explain, journal, compile errors
cargo build -p facade-mcp-native --release
python3 -B facade/native/client.py target/release/facade-mcp-native facade/demo/dcf/book.json facade/demo/dcf/app.facade.json /tmp/j.jsonl   # E2E OK
npx @modelcontextprotocol/inspector --cli target/release/facade-mcp-native --book … --facade … --method tools/list --strict
facade/build-wasm.sh && (cd facade/worker && npm ci && ./run-demo.sh 60)   # wrangler dev, 27 assertions, evict + restart restore
# re-run by the lead at 19:35 UTC on the final wasm (with journalSince): "client full=0 verify=0", exit 0
cargo run --release -p engine-facade --example bench -- <book.json> facade/demo/dcf/app.facade.json
```

## 5. Measurements

Capy cloud VM (x86_64, 4 vCPU), rustc 1.99.0, Node 24.22.3, wrangler 4.173.1 / workerd 1.20261208.1, MCP SDK 1.32.2, rmcp 3.13. Percentiles are nearest rank.

| What | Demo book (104 formulas) | 12,104-formula book |
|---|---|---|
| Native load + compile facade | 1.9 ms | 54.8 ms |
| Native set_discount_rate (1 cell) | p50 0.140 / p95 0.151 ms | p50 5.88 / p95 6.41 ms |
| Native set_growth_assumptions (5 cells) | 0.154 / 0.167 ms | 10.19 / 10.37 ms |
| Native get_valuation | 0.010 / 0.011 ms | 0.010 / 0.011 ms |
| Native explain (spike walker) | 0.295 / 0.307 ms | **45.6 / 58.7 ms** (truncated at 200 cells) |
| WASM in Node: load / set_discount_rate / explain | 86 ms / 0.26 ms / 0.52 ms | 212 ms / 9.1 ms / **72 ms** |
| workerd round trip (HTTP+MCP+DO), n=60 | get 4.4/6.0, set 5.5/7.6, explain 5.4/8.8 ms | not run |
| Native stdio round trip set_discount_rate, n=100 | 0.70 / 0.93 ms | not run |

| Size / cold start | Value |
|---|---|
| `engine_facade_wasm_bg.wasm` | 3,141,687 B raw / 591,800 B brotli. `wasm-opt -Oz` saves only 1.3% brotli. Fits both Workers plan limits. |
| Worker JS bundle | 689 KB / 113 KB brotli. Minified: 320 KB / 82 KB. About 70% is ajv+zod, which SDK v1 pulls in. |
| wrangler dry-run upload | 3,766 KiB / 1,012 KiB gzip |
| Native rmcp binary | 12.9 MB, 10.2 MB stripped. Spawn to first `tools/list` 10 ms. |
| First DO in a fresh workerd process | 46–208 ms. Later new workbooks: first call 10–16 ms. |
| Restore | 66 deltas: first call 30–36 ms (workerd). 1,000 deltas: 191 ms (Node), linear. |

Token sizes (o200k_base) for one WACC change on the demo book:

| Payload | Tokens |
|---|---|
| Raw M2 MutationDiff (1 input + 48 dependents) | 2,760 |
| Facade reply, structured + text | 427 |
| Facade reply, structured only | 312 |
| Same 7 KPIs at 6 significant digits, before/after/unit | 174 |
| Same 7 KPIs as compact `[before, after]` pairs | 108 |
| `tools/list` (5 tools) | 977 |
| get_valuation | 322 |
| explain without `cells` / with `cells` | 583 / 2,633 |

## 6. What M6 needs from M3 and M4 (write these into the M6 gate)

### From M3 (`trace_cell`, integrity)
1. **A public `engine-core` API** such as `trace_cell(sheet_id,row,col) -> LineageProof` over **stable sheet IDs**. The proof has leaves (cell, authored input, value, **last-writing tx_id**) and formula nodes (cell, formula, value), and is **built from the AST**. It must resolve defined names, ranges, and cross-sheet refs, and **flag dynamic refs** (INDIRECT/OFFSET) instead of silently omitting them. The spike walker scans text and misses all three.
2. **Bounded output.** On a 10k book the cone of one KPI covers about 10k cells. The proof needs range collapsing (shared-template runs reported once, as M4 does) or a `max_nodes` cap that reports `truncated` deterministically. Otherwise explain cannot meet any token budget.
3. **Latency.** The M3 gate's p99 < 1 ms native target makes explain viable. The spike's 45 ms native / 72 ms WASM on 12k formulas is the number to beat.
4. **Leaf tx_ids, to name a tool.** The facade can map tx_id to the tool call that produced it, so explain can say "wacc last set by `set_discount_rate` at tx 7". That needs the tool name and tx stored in the host journal, which the TS host and the native JSONL journal can already add.
5. **Formula identity.** The facade must refuse to bind inputs to formula cells. M2's `formula_hash: null` does not prove a literal (`+A1`/`-A1`). M3 must expose `is_formula(cell)` or equivalent, and the facade compile step should use it instead of the spike's text heuristic.
6. **`verify_integrity()` results as tool output.** `explain` and `get_valuation` should carry integrity flags on the KPI's cone (FormulaOverrideDetected, orphan rows, #CIRC!). The spike's "undeclared constants" list is a weaker version of this.

### From M4 (`describe_model`, named inputs, semantic patch)
1. **Named inputs in the workbook.** `Edit` has no defined-name op, and `engine-core` has no names API, so the spike uses facade-local refs. M6 needs either `Edit::DefineName{name, ref}`, journaled in the M2 RowDelta, or a stated decision that names live in the facade file. Decide this before M6 is written; it changes the facade schema (`"ref"` vs `"name"`).
2. **`describe_model` output that seeds a facade.** The detected editable parameters (inputs), KPIs (outputs) and their labels should map 1:1 to `inputs`/`outputs`, so a `facade init` command can draft `app.facade.json` from a digest. This needs a stable identifier per detected parameter and KPI.
3. **`apply_semantic_patch` is the update tool's engine.** A facade update tool is a pre-bound semantic patch. Converge the two: M6 update = validate, then `apply_semantic_patch`, then filter to declared outputs. That keeps one moved-KPI encoder.
4. **One reply encoding and token budget shared with M4.** The ≤ 200-token diff ratchet is met by the facade only if the encoding fixes precision (174 tokens at 6 significant digits; 312 at full f64). The gate must say whether replies carry exact values (the M2 hex bits are exact but expensive) or presentation-rounded values with exact values on request.
5. **Typed sets.** The facade writes values as user-input strings and depends on IronCalc's parser (locale, `%`, dates). A typed `Edit::SetValue{number|bool|text}` would remove a class of parse ambiguity. A 2-cell M2 proposal is enough.
6. **Preview or conditional commit.** Post-state guards need either `apply_batch` with a predicate, or a dry run that does not consume a tx_id. Without one, a rejected update costs two journaled transactions, and history shows the bad state transiently.

## 7. Proposed M6 gate items (precise enough to lock)

1. **Compile rejects**: < 3 or > 8 tools; a ref to an unknown sheet or cell; an input bound to a formula cell, including `+A1`/`-A1` forms (via the M3 identity API); overlapping inputs; an output overlapping an input; an unknown input, output or target in a tool; a pin mismatch.
2. **Surface**:
   - MCP `tools/list` equals the declared names and schemas exactly, under both hosts.
   - The WASM `WebAssembly.Module.exports()` set equals an allow-list.
   - `tools/call` for any undeclared name returns -32602.
3. **No raw mutation (property test).** For random call sequences over declared and undeclared tools, with random JSON arguments (including coordinate-shaped and formula-shaped strings), every cell outside the declared input cells keeps its authored input byte-for-byte. Every committed `changed_inputs` ⊆ declared input cells. Text inputs never store a formula.
4. **Atomicity.** Each accepted update commits exactly 1 tx (2 with a guard rollback, if kept). Each rejected call commits 0 tx and leaves the journal unchanged.
5. **Moved-only.** The reply's `moved` keys equal exactly the declared outputs with at least one cell in that tx's MutationDiff, and the values bit-match the oracle replaying the same edits.
6. **Explain via M3.** The drivers set equals the declared inputs among `trace_cell` leaves. The p99 budget is inherited from M3, plus a token cap.
7. **E2E.** Through only the declared tools (+ explain/trace), a scripted MCP client drives the gatekeeper's 10k DCF and freight-tariff fixtures over (a) Streamable HTTP in `wrangler dev` and (b) native stdio. It asserts KPI values against the oracle.
8. **Persistence.** After DO eviction and a process restart, `get_valuation` is identical. Restore is checked against the M2 journal.
9. **Budgets.** Reply tokens ≤ 200 for a 3-assumption update on a 10k fixture (shared with M4). The WASM brotli size is recorded per tier (M5).

**Open decision for the Captain or gatekeeper.** PLAN.md says "5 generated domain tools + trace_cell". If `trace_cell` is exposed with **arbitrary coordinates**, callers get read access to every cell, though still no writes. The spike restricts tracing to declared KPIs (an `enum` of targets) and exposes coordinates only inside the proof. I recommend the gate pin the KPI-restricted form.

## 8. Risks

- **Restore determinism.** `restore` replays the *load* batch at the first journaled delta's clock and seed, because the load batch is not journaled. Volatile books (NOW/RAND) need the load clock and seed journaled or pinned in the facade.
- **Journal growth.** Restore cost is linear (191 ms at 1,000 deltas). Long-lived workbooks need snapshot or compaction. M2 has no snapshot format; it was out of scope.
- **Full recalc per call.** 5.9–10 ms native and about 9 ms WASM per update on a 12k-formula book is fine for agents. A 100k book will be about 10× that. Partial recalc stays parked (`m2-incremental`), per David's M2 decision.
- **Bundle.** SDK v1 pulls in ajv and zod. MCP SDK v2 (`@modelcontextprotocol/server`) and Cloudflare's `createMcpHandler` are the forward path; not tried.
- **Schema portability.** Union types and bare `{}` trip strict clients. Keep a portability lint (`inspector --strict`) in the gate.
- **Workbook format.** Fixtures are M2 `Edit` lists. `.xlsx` import is M5 tier3, so the M6 fixtures and facades must use sheet names that survive whatever the gatekeeper locks.
- **Units.** Only multiplicative scale is supported, with correctly rounded division for 1/n scales. Currency conversion and dates are out of scope.

## 9. Reusable files

| Path (branch `spike/m6-facade`) | Reuse |
|---|---|
| `crates/engine-facade/src/{lib,spec,refs}.rs` | Spec types, compile checks, schema generation, call semantics, moved-KPI mapping. Replace `refs::precedents` and the explain walker with M3 `trace_cell`. |
| `crates/engine-facade/tests/dcf.rs` | 8 behavioral tests; a basis for the gatekeeper's M6 suite (gatekeeper-owned in the real build). |
| `crates/engine-facade/examples/{bench,tokens}.rs` | Latency and token measurement. |
| `crates/engine-facade-wasm/src/lib.rs`, `facade/build-wasm.sh` | The locked WASM surface (wasm-bindgen 0.2.130, `--target web`). |
| `crates/facade-mcp-native/src/main.rs`, `facade/native/client.py` | rmcp 3.13 stdio host with a JSONL journal, and a raw JSON-RPC E2E client. |
| `facade/worker/src/{index,core}.ts`, `client.mjs`, `run-demo.sh`, `scripts/*` | Workers host (Worker + SQLite DO + SDK 1.32.2 `Server` + stateless Streamable HTTP), SDK client E2E with 27 assertions, sizes and cold-start scripts. Drop `src/agent.ts`, `wrangler.agent.jsonc` and the admin endpoints (`ADMIN_ENABLED`) before shipping. `prepare.mjs --stub` is dead since `stub/` was removed. |
| `facade/demo/dcf/{gen_book.py,book.json,app.facade.json}` | Demo DCF plus the 12k-formula scale variant. |
| `facade/evidence/*` | Transcripts, tools/list, workerd notes. |

Builder ownership note: in the real M6, `engine-facade*` and `facade-mcp-native` sit under `crates/` and are builder-owned. `facade/worker/` is a new top-level path, so the M6 gate should assign it explicitly.
