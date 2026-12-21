# ChiselKit Sheet

A headless spreadsheet engine for AI agents and the programs that host them.
It runs real spreadsheet formulas in Rust or WebAssembly, tells you exactly
which cells each edit changed, and keeps a history you can undo and replay to
the same bits. It is built on a fork of
[IronCalc](https://github.com/ironcalc/IronCalc).

## The problem

An agent is working in a small revenue model. Growth is 5%, base revenue is
1,000, and year-three revenue is `=BaseRevenue*(1+GrowthRate)^3`. Someone asks:
*what does year three look like at 8%?*

To answer well, the agent needs more than a number:

- **The recalculated answer**, computed with spreadsheet semantics rather than
  a formula it re-implemented in Python: 1,157.625 becomes 1,259.712.
- **The exact list of what changed**: the one input it wrote and every formula
  that moved because of it, so it can report its work and check it without
  re-reading the workbook.
- **A history it can trust**: undo the edit, revert to an earlier point, or
  replay the journal tomorrow and get the same values bit for bit, even for
  `NOW()` and `RAND()`.

Editing the .xlsx file with a library gives an agent none of this: the
formulas do not recalculate, and nothing records what moved. ChiselKit Sheet is
an engine you embed instead, so every edit comes back as data: the new values,
a diff, and a journal entry.

## Try it

### One input, one diff (Rust)

You need Rust, Cargo and `jq`. From the repository root, this builds a tiny
shop book (3 units at 5 each, sales `=B1*B3`) and sells one more unit. It uses the [core CLI harness](crates/diff-harness/m4/candidate/src/main.rs),
which shows the catalogue and diff that the MCP server deliberately hides.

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

The first line is what the agent sees instead of a grid: `Units` and `Price`
are labelled inputs at B1 and B3, and `Sales` is a labelled output at B5. The
second line is the diff for transaction 2 (transaction 1 loaded the book):
output 0, `Sales`, moved from **15 to 20**. The Base64 holds those two values
as big-endian binary64, so nothing is rounded on the way out. `other` counts
and hashes any other formulas that changed; here there are none.

### The revenue model in WebAssembly (Linux, Node 24)

This is the example from the top of this page, run through the WebAssembly
engine a host would ship. It opens an .xlsx file, changes `GrowthRate` from 5%
to 8%, journals the edit, restores the workbook from the original file plus
the journal in a fresh engine instance, checks the restored values bit for
bit, then exports and reopens the result.

```sh
rustup target add wasm32-unknown-unknown
scripts/install-m5-wasm-tools.sh "$HOME/.cache/sheet-m5-tools"
export PATH="$HOME/.cache/sheet-m5-tools/bin:$PATH"
(cd sheets/worker && npm ci && npm run build)
node crates/engine-wasm/examples/revenue.mjs sheets/worker/dist/engine.wasm
```

It checks two versions of the model and prints the folder it wrote each
exported file to:

```text
v1 'Assumptions'!$B$1: 5% → 8%; Year3Revenue 1157.625 → 1259.712; target/revenue-…/v1.xlsx
v2 'Assumptions'!$B$3: 5% → 8%; Year3Revenue 2315.250 → 2519.424; target/revenue-…/v2.xlsx
```

The tools script downloads pinned, checksummed Binaryen, wasm-bindgen and
workerd releases (Linux x86_64 and AArch64 only). The
[example](crates/engine-wasm/examples/revenue.mjs) is short and is the best
introduction to the session API.

## What you can build on

| Surface | What it is | Start here |
| --- | --- | --- |
| Rust library | `engine_core::Workbook`: load cells, apply atomic batches, get a [mutation diff](docs/contracts/m2.md) that separates the inputs you wrote from the formulas that recomputed. | [crates/engine-core](crates/engine-core/src/lib.rs) |
| WebAssembly session | An import-free module with a JSON interface: open .xlsx or CSV, resolve names, read, apply, journal, restore, export. | [session contract](docs/contracts/m8.md), [example](crates/engine-wasm/examples/revenue.mjs) |
| MCP server | Turns a workbook into a closed set of 3–8 domain tools (`set_units`, `get_sales`), over stdio or a Worker with a Durable Object. Agents never see raw cell writes. | [facade contract](docs/contracts/m6.md) |
| Hosted workbooks | A private Cloudflare Worker with one SQLite Durable Object per workbook: change data on every write, undo, `revertTo`, reads at a past transaction, `changesSince`, `fork`, CSV and .xlsx import, rows, columns, tabs, names and number formats. | [sheets/worker](sheets/worker/src/index.ts); contracts for [hosting](docs/contracts/m10.md), [editing and undo](docs/contracts/m11.md), [imports and limits](docs/contracts/m12.md) |

Agents also get three ways to understand a workbook before touching it.
`describe_model(token_budget)` returns a complete [catalogue](docs/contracts/m4.md)
of labelled inputs, names, outputs and tables within a token budget, or refuses; it
never returns a partial set. [`trace_cell`](docs/contracts/m3-lineage.md)
shows a result's formulas, values and reads down to the transaction that set
each input. [`verify_integrity`](docs/contracts/m3-integrity.md) flags
hard-coded values that override a formula, numeric rows left out of the sum
beside them, and circular references.

## Serve a workbook to an agent over MCP

Describe the tools you want as JSON, generate a bundle from the shop book
above, and serve it. This creates `set_units`, `set_price` and `get_sales`;
only `sales` is readable.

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

**Over stdio**, point your MCP client at this command, run from the
repository root:

```sh
target/debug/engine-facade-cli stdio --bundle target/shop/bundle.json --journal target/shop/shop.jsonl
```

Calling `set_units` with these parameters returns
`{"sales":["number","4034000000000000"]}` as `structuredContent`: 20, as
the 16 hex digits of its binary64 bits.

```json
{"name":"set_units","arguments":{"value":4},"_meta":{"chiselkit.dev/requestId":1}}
```

**As a Worker with a Durable Object**, with Bash, Node 24 and npm:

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
Each workbook ID selects its own SQLite-backed `FacadeObject`. `HOST` fixes
the clock and seed for this demo; leave it out for live values.

> **Security.** The [local configuration](tests/m6/config.capnp) does not
> authenticate callers. Put your own access control in front of every workbook
> before you expose the endpoint.

## What it promises

- **Determinism you can replay.** Every transaction journals its clock and
  seed. `NOW()` and `TODAY()` read the journaled clock, and `RAND()` draws
  from a stream keyed by the seed, the transaction and the cell. Replaying a
  journal on the same build gives the same values bit for bit.
- **Exact numbers.** Results carry each number as its exact binary64 bits
  (16 hex digits), never a rounded decimal. Stdio and HTTP validate the
  original numeric text, so `9007199254740993` is accepted for an `integer`
  parameter and refused for a `number`. Clients must not round inputs before sending them.
- **Exactly-once writes, when you ask.** Send the same positive
  `chiselkit.dev/requestId` on every retry of one operation and it commits
  once, and a retry returns the original result even after later edits.
  Never reuse an ID for a new operation. Without one, every successful call
  writes again. Receipts last as long as the workbook; over stdio, pass
  `--journal` to keep them across restarts.
- **Atomic batches.** A batch of edits commits completely or not at all, and
  a refused batch changes nothing.
- **One time zone database.** Native and WebAssembly builds both use
  [IANA 2026e](crates/engine-tzdata/tz/NEWS), never the host's local rules.

## Limits and known problems

Sheet is young and its limits are deliberate. These are the ones that matter
before you depend on it.

**Formula behaviour.** Results are checked against a [pinned copy of
IronCalc](oracle/PINNED), not against Excel itself. Where Excel's documented
behaviour and LibreOffice agree that IronCalc is wrong, Sheet follows Excel
and records the difference in a [register](tests/m11/deviations.toml) (today:
how references and names adjust when rows, columns and tabs change, and how
some number formats render). Native and
WebAssembly results can differ in the last bit of some floating-point
functions, so replay is same-build, same-target.

**Size.** The hosted Worker refuses a write that would take a workbook past
100,000 populated cells, 25,000 formula cells or 50 tabs, and an import over
4 MiB. One call can apply up to 500 edits and read up to 10,000 cells, and
formulas nest at most 64 deep. Every edit recalculates the whole workbook:
recalculating only what an edit affects is being built but is not switched on.

**Known failures inside those limits** (not yet fixed):

- Dynamic-array formulas over whole columns, such as `=FILTER(A:A, …)`,
  `SORT`, `SORTBY` or `UNIQUE` of a whole column, or `=A:A*2`, make the
  edit fail. Nothing already saved is lost, but an .xlsx file containing them
  may fail to import, or be very slow on every later call.
- A large report built from many `SUMIFS` can take tens of seconds per edit
  inside the formula limit, and may not reopen once it leaves memory.
- `trace_cell` can fail on range-heavy workbooks and on whole-column
  references such as `SUM(A:A)`.
- Some whole-column lookups (`MAX` with `INDEX`/`MATCH`) on 100,000 cells
  make every later call reopen the workbook, at seconds per edit.
- Near the cell limit, reverting to a point before rows were inserted can
  fail, and format, structure and name edits take seconds and a lot of memory.
- In a rare spill case (one edit frees cells another dynamic array held and
  spills a new array into them), the result is `#CIRC!` where a fresh
  calculation gives the right value. After a hosted workbook is restored from
  a snapshot, a circular reference can show `#ERROR!` instead of `#CIRC!`.
- On .xlsx import, a styled but empty cell becomes 0, and a workbook with a
  what-if data table is refused as a whole.

**Trust.** The Rust and WebAssembly session handles are not an authorization
boundary, and their inputs and storage must be trusted. The hosted Worker has
no public route and trusts the caller that reaches it through a Service
Binding to authenticate people and pass their role. Give the engine a time
and memory budget of its own when it handles workbooks you did not write.

## Choose a WebAssembly build

[Tiers](tiers.toml) are additive Cargo features, so a host ships only what
it uses. A formula that needs a missing function is refused with
`CapabilityNotInstalled` and the tier it requires; to upgrade, replay the same
journal on a larger build. Approximate sizes of the optimized modules on Linux
x86_64, measured on 2026-12-20; each commit moves them by a few kilobytes.

| Build | Adds | Raw | Brotli |
| --- | --- | ---: | ---: |
| `tier0_calc` | Arithmetic, SUM, AVERAGE, MIN, MAX, IF, ROUND | 0.94 MB | 256 KB |
| `tier1_table` | Lookups, conditional sums, text, dates, FILTER, SORT, UNIQUE | 1.17 MB | 315 KB |
| `tier2_finance` | IronCalc's 55 financial functions, LET, LAMBDA | 1.29 MB | 335 KB |
| `tier3_full` | Every remaining IronCalc function, including NOW, TODAY and RAND | 2.98 MB | 544 KB |
| `tier3_full` + `xlsx_io` | .xlsx import and export (the hosted Worker's build) | 5.00 MB | 1.04 MB |

The release gate fails any build over its size ceiling; the ceilings and the
measuring script are in [tests/m5/wasm](tests/m5/wasm/README.md). WebAssembly
builds carry no tokenizer, so `describe_model` bounds a catalogue by its UTF-8
length and can answer `BudgetUnverified`.

## How it's verified

Each feature starts as a written [contract](docs/contracts/) with independent
tests, written before the implementation. Results are compared against
pristine IronCalc, adversarial review rounds turn every failure found into a
regression test, and [`scripts/verify.sh`](scripts/verify.sh) checks the
reference copy's hashes and runs the gates. Those include native against
WebAssembly comparisons, real stdio and workerd calls, crash, restart and
failed-storage tests (acknowledged writes survive; retries return
byte-identical results), and a [TLA+ model](spec/Workbook.tla) of the retry
protocol, checked for two agents with two operations each, not for network
delivery. [STATUS.md](STATUS.md) has the measurements and
[docs/ci.md](docs/ci.md) the CI setup.

## License and attribution

[MIT](LICENSE) © Intentionality Software.

ChiselKit Sheet is a fork of [IronCalc](https://github.com/ironcalc/IronCalc)
(MIT OR Apache-2.0; © EqualTo GmbH, the IronCalc contributors and IronCalc
GmbH). `crates/engine-base` and `crates/engine-xlsx` are modified
derivatives of IronCalc's crates, and [oracle/](oracle/PINNED) holds the
pinned upstream sources used as the reference. IronCalc's license texts are
kept in [LICENSE-MIT](LICENSE-MIT) and [LICENSE-APACHE](LICENSE-APACHE).
[NOTICE](NOTICE) lists the third-party material in this source tree (IronCalc,
Unicode CLDR locale data, Sun's Bessel function code, chrono-tz and the IANA
time zone database) and what to collect when you redistribute binaries.

---

## ChiselKit

ChiselKit is a family of headless, deterministic document and tool engines built for both AI agents and people:

- [ChiselKit Brain](https://github.com/IntentionalitySoftware/chiselkit-brain) — Optional TypeScript runtime for journals, snapshots, undo, and external jobs.
- [ChiselKit Calendar](https://github.com/IntentionalitySoftware/chiselkit-calendar) — Headless RFC 5545 calendar, recurrence, time-zone, and slot-finding engine.
- [ChiselKit Deck](https://github.com/IntentionalitySoftware/chiselkit-deck) — Early prototypes for measured-fit slide layouts and editable PPTX/PDF export.
- [ChiselKit Diagram](https://github.com/IntentionalitySoftware/chiselkit-diagram) — Feasibility research and plan for semantic graph editing and layout.
- [ChiselKit Doc](https://github.com/IntentionalitySoftware/chiselkit-doc) — Headless Word and Markdown review engine with proposals and replay.
- [ChiselKit Ledger](https://github.com/IntentionalitySoftware/chiselkit-ledger) — Phase 0 contract and verified fixtures for double-entry accounting.
- [ChiselKit Plan](https://github.com/IntentionalitySoftware/chiselkit-plan) — Stage 0 specification and verified reference for project scheduling.
- [ChiselKit Sheet](https://github.com/IntentionalitySoftware/chiselkit-sheet) — Headless Rust/WASM spreadsheet engine compatible with Excel formulas.
- [ChiselKit Video](https://github.com/IntentionalitySoftware/chiselkit-video) — Headless timeline editor prototype with deterministic render planning.
