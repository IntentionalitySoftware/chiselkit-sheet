# ChiselKit Sheet

ChiselKit Sheet is a headless Rust and WebAssembly spreadsheet engine for AI
agents, derived from [IronCalc](https://github.com/ironcalc/IronCalc). Give an
agent named inputs and outputs instead of a grid. The engine runs the formulas,
records the inputs needed for deterministic replay and can explain a result
down to the transaction that set each input.

## Change one assumption

Three units at $5 each give $15 in sales. What changes if we sell four?
Run this from the repository root with Rust, Cargo and `jq`. This uses the
[core CLI harness](crates/diff-harness/m4/candidate/src/main.rs) to see the
actual catalogue and diff; the public MCP server deliberately hides both.

```sh
mkdir -p target/shop
echo '{"sheets":[[1,"Sheet1"]],"names":[],"cells":[[1,1,1,"Units"],[1,1,2,"3"],[1,3,1,"Price"],[1,3,2,"5"],[1,5,1,"Sales"],[1,5,2,"=B1*B3"]]}' > target/shop/book.json
{
  cat target/shop/book.json
  echo '{"describe":1500}'
  echo '{"patch":[["p","Sheet1","Units","4"]]}'
} | cargo run -q --manifest-path crates/diff-harness/m4/candidate/Cargo.toml |
  jq -r '.digest // .diff // empty'
```

```jsonl
{"s":[[1,"Sheet1"]],"n":[],"p":[["Units",1,1,2],["Price",1,3,2]],"k":[["Sales",1,5,2]],"t":[],"f":[]}
{"tx":2,"k":[[0],"QC4AAAAAAABANAAAAAAAAA=="],"other":[0,"47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="]}
```

The first line locates `Units` at B1, `Price` at B3 and `Sales` at B5.
Transaction 1 loaded the book. In transaction 2, KPI index 0 (`Sales`) moved
from **15 to 20**. The Base64 payload holds those two big-endian binary64
values. `other` counts and hashes changed non-KPI dependents; here there are
none. Direct edits aren't counted as dependents.

## Serve the same book over MCP

Generate a closed set of tools from the book and a JSON schema. This example
creates `set_units`, `set_price` and `get_sales`. Only `sales` is exposed as
an output or as a target for the additional `trace_cell` tool.

```sh
jq -n '{tools: ["Units","Price",null |
  {name: (if . then "set_" + ascii_downcase else "get_sales" end),
   description: (if . then "Set " + . else "Read sales" end),
   inputSchema: {type:"object", additionalProperties:false,
     properties:(if . then {value:{type:"number"}} else {} end),
     required:(if . then ["value"] else [] end)},
   writes:(if . then {value:["p",1,.]} else {} end),
   outputs:{sales:["k",1,"Sales"]}}]}' > target/shop/app.facade.json
cargo build -p engine-facade-cli
target/debug/engine-facade-cli generate --book target/shop/book.json \
  --facade target/shop/app.facade.json --out target/shop/bundle.json --budget 1500
```

**Stdio.** Configure your MCP client to launch this command from the repo root:

```sh
target/debug/engine-facade-cli stdio --bundle target/shop/bundle.json --journal target/shop/shop.jsonl
```

After initialization, send these `tools/call` parameters. The result's
`structuredContent` is `{"sales":["number","4034000000000000"]}` (20).

```json
{"name":"set_units","arguments":{"value":4},"_meta":{"chiselkit.dev/requestId":1}}
```

**Worker + Durable Object.** With Bash, Node 24 and npm, start a separate local
workbook using the same bundle and the repository's workerd configuration:

```sh
rustup target add wasm32-unknown-unknown
(cd facade/worker && npm ci && npm run build)
cp facade/worker/dist/{worker.mjs,facade.wasm} tests/m6/config.capnp target/shop/
echo '{"load":{"clock_ms":1704067200000,"seed":73},"edit":{"clock_ms":1740787200000,"seed":227}}' > target/shop/host.json
mkdir -p target/shop/state
(cd target/shop && npx --yes workerd@1.20261209.1 serve config.capnp \
  -d state="$PWD/state" -s http=127.0.0.1:8787)
```

Connect an MCP Streamable HTTP client to `http://127.0.0.1:8787/mcp/shop`.
Each workbook ID selects one SQLite-backed `FacadeObject` in `FACADE`.
`BUNDLE` and `HOST` are **text** bindings. This demo fixes clock and seed;
omit `HOST` for live inputs. The [local config](tests/m6/config.capnp)
doesn't authenticate callers. Enforce access to each workbook before
exposing the endpoint. See the [facade contract](docs/contracts/m6.md).

## Embedding the engine

Start with [`engine_core::Workbook`](crates/engine-core/src/lib.rs).
`with_schema` declares sheets and names; `apply_batch` loads cells and
returns a [mutation diff](docs/contracts/m2.md) separating inputs from
recomputed dependents. Row deltas let the host replay edits without storing
a workbook blob per transaction.

Call `describe_model(token_budget)` before `apply_semantic_patch`, including
after reopening. It returns a complete [catalogue](docs/contracts/m4.md) or
refuses the budget, never a partial set of bindings.

| Route | What the agent can do |
| --- | --- |
| `p` | Edit one uniquely labelled parameter. Facade bindings use stable sheet IDs; core patches use the sheet name. |
| `n` | Address a declared fixed name by zero-based row and column offsets, e.g. `["n","Rates",2,0,"0.05"]` in a patch. |
| `t` | Inspect an inferred table and its columns. Inference never grants a write. |
| `k` | Read a labelled output and track it by catalogue index in the diff. |

A patch is atomic. Writing through `t` or `k` rejects the batch with
`UndeclaredExtent`. For multi-cell writes, declare a fixed named range.
The facade accepts only 3–8 declared domain tools and binds writes to
literals; it never exposes raw patches. [`trace_cell`](docs/contracts/m3-lineage.md)
shows current formulas, values, reads and leaf transaction IDs, not execution
history. [`verify_integrity`](docs/contracts/m3-integrity.md) checks for
formula overrides, orphan numeric rows beside sums and static cycles. A
computed `INDIRECT` destination alone isn't a static reference.

The first trace after a commit builds the graph. In two native release
runs on the ten fixtures (4 vCPUs, `2f3a5d2`), that took 9–20 ms per book;
the worst per-book p99 was 0.162 ms. See [benchmark details](STATUS.md).

## Choose a WASM build

Measured [core artifacts](STATUS.md#artifacts-gate-measured-testsm5wasmgatepy),
in bytes, excluding the separate MCP wrapper. [Tiers](tiers.toml) are additive.

| Build | Adds | Raw | Brotli |
| --- | --- | ---: | ---: |
| `tier0_calc` | Arithmetic, SUM, AVERAGE, MIN, MAX, IF, ROUND | 802,258 | 234,357 |
| `tier1_table` | Lookups, conditional sums, text, dates, dynamic arrays | 962,452 | 273,044 |
| `tier2_finance` | Financial functions, LET, LAMBDA | 1,052,986 | 289,958 |
| `tier3_full` | Remaining IronCalc functions, including NOW, TODAY and RAND | 2,476,239 | 463,579 |
| `tier3_full` + `xlsx_io` | XLSX import/export | 3,096,208 | 643,602 |

An unavailable function returns `CapabilityNotInstalled` with the required
tier. Promote by replaying the same journal. The native default includes an
exact tokenizer; WASM uses a conservative UTF-8 byte bound and can return
`BudgetUnverified`. The 1,500-token catalogue and 200-token three-input diff
limits are tested on ten 10,000+ cell fixtures, not arbitrary layouts.

## Guarantees and limits

- **Formula parity.** Differential tests compare typed values, number bits
  and errors to [pinned IronCalc](oracle/PINNED), not Excel. The reference
  is target-specific: even `powf` can differ by a bit between native and
  WASM. [Cycles and volatile functions](docs/contracts/m5.md) have explicit
  rules: `=IF(FALSE,A1,7)` in A1 is `#CIRC!` even in the dormant branch.
  Dynamic loops require a value read. Clock and seed are journaled; random
  draws are keyed by transaction and cell.
- **One time zone database.** The release contract requires both native
  and WASM to use [IANA 2026e](crates/engine-tzdata/tz/NEWS), not the host's
  local rules. The reference is pinned WASM/ICU. The [zone tests](tests/m5)
  check named zones and offsets; the [transition sweep](STATUS.md) also
  covers recurring daylight-saving rules beyond 2099.
- **Exact transport.** Stdio and HTTP validate the original numeric text.
  `9007199254740993` is valid for `integer` but refused for `number`.
  `number` accepts exact binary64 values or shortest round-trip spellings
  like `0.1`. Results use 16 hex digits for the bits, not arbitrary-precision
  decimal math. Clients must not round inputs before sending them.
- **Exactly-once writes are opt-in.** Keep the same positive safe integer
  `chiselkit.dev/requestId` across retries, not just the JSON-RPC ID.
  Never reuse it for a new operation: the original result wins even after
  later edits. Without a key each successful call writes again. Receipts
  live as long as the workbook; stdio needs `--journal` across restarts.
  The [TLA+ model](spec/Workbook.tla) checks a bounded protocol (two agents,
  two operations each), not network delivery or Cloudflare replication.

## How it's verified

The gatekeeper defines [contracts](docs/contracts/) and independent tests
before the builder implements them. Adversarial rounds turn failures into
regressions. [`scripts/verify.sh`](scripts/verify.sh) checks the oracle's
hash manifest and runs the gates. These include native/WASM comparisons,
real stdio and workerd calls, and [protocol checks](docs/contracts/m7.md)
using everystate to model-check TLA+ and compare host traces against it.
Crash, restart and failed-storage tests check that acknowledged writes
survive and retries return byte-identical results. See [STATUS.md](STATUS.md)
for measurements and [CI setup](docs/ci.md) for the environment.

## License

[MIT](LICENSE) © Intentionality Software. See [NOTICE](NOTICE) for IronCalc,
Unicode locale data, time zone sources and other third-party terms.
