# ChiselKit Sheet: Plan of record

Source: David Turner, 2026-12-10. The "Captain amendments" section at the end is binding and overrides the original text where they conflict.

**M2 scope update (David Turner, 2026-12-10):** the [full-recalculation contract](contracts/m2.md)
supersedes the incremental M2 design and its work budget below. Keep exact diffs
and SQLite row-delta replay; measure native and WASM edit latency before deciding
whether to resume `m2-incremental`.

# Multi-Agent Orchestration & Provider Assignment

Run this build as a milestone-gated loop using three strictly partitioned agent roles across separate providers. NEVER run two write-agents on the same directory concurrently, and NEVER persist a single conversation across milestones—start a fresh agent session per milestone turn, reading state from Git + `STATUS.md` + `scripts/verify.sh` output.

## Roles, Models, and Write Boundaries

1. **GATEKEEPER / ADVERSARIAL BREAKER — Assign to: Codex (high-reasoning)**
   - **Exclusive Write Paths:** oracle/, scripts/verify.sh, scripts/oracle.sha256, crates/diff-harness/, tests/
   - **Forbidden Write Paths:** crates/engine-*, tiers.toml
   - **Mandate:**
     - In Milestone 1, lock oracle/ironcalc-upstream, generate scripts/oracle.sha256, and wire scripts/verify.sh to fail immediately if oracle/ ever mutates.
     - After every Milestone commit from BUILDER, attempt to BREAK the implementation by writing hostile proptest generators, ugly multi-sheet formulas (spilled arrays, #DIV/0!, circular refs, blank-vs-zero coercion, silent formula-to-literal tampering, WASM host-boundary calls).
     - **Referee Rule:** Every differential formula test added MUST execute against oracle/ironcalc-upstream first and pass there. You may only fail BUILDER on divergences from oracle or explicit numeric spec budgets (<= 1,500 digest tokens, <= 200 diff tokens, monotonic .wasm.br tier sizes, 100% tamper detection).

2. **ARCHITECT / BUILDER — Assign to: Claude (Opus / Sonnet)**
   - **Exclusive Write Paths:** Cargo.toml, tiers.toml, crates/engine-*, STATUS.md
   - **Forbidden Write Paths:** oracle/, scripts/verify.sh, scripts/oracle.sha256, crates/diff-harness/, tests/ (may add unit tests inside crates/engine-*/src only; cannot edit integration/oracle tests).
   - **Mandate:** Implement Milestones 1–6 cleanly against ironcalc_base using minimal core hooks so upstream merges stay clean. Delegate high-volume boilerplate tasks to WORKER before integrating.

3. **MECHANICAL WORKER — Assign to: Cursor model**
   - Invoked on-demand by BUILDER on isolated scratch branches for:
     - Generating the 10 realistic 10,000+ cell multi-sheet fixtures (DCF, SaaS cohort, freight tariff, cap table waterfall, inventory ledger).
     - Applying mechanical #[cfg(feature = "...")] annotations across function-registration tables for tiers.toml profiles.
     - Running iterative cargo check / clippy / wasm32-unknown-unknown compile-fix sweeps.

## Execution Loop Per Milestone (1 through 6)

1. **GATEKEEPER** writes/updates the milestone's executable acceptance gate in scripts/verify.sh and tests/, confirms the gate fails before implementation (and that oracle checks pass on oracle/), and commits "test(mN): lock milestone N verification gate".
2. **BUILDER** (+ WORKER for bulk fixtures/feature tags) implements Milestone N inside crates/engine-* until scripts/verify.sh exits 0, updates STATUS.md (recorded .wasm.br byte sizes + o200k_base token counts), and commits "feat(mN): complete milestone N".
3. **GATEKEEPER** runs one dedicated Red-Team Pass (max 2 rounds per milestone): inspects BUILDER's diff for shortcuts, hardcoding, browser-only WASM imports, or uncovered edge cases, and commits new adversarial tests to tests/ / crates/diff-harness/.
   - If scripts/verify.sh fails: hand the exact failing output back to a fresh BUILDER session to fix.
   - Once GATEKEEPER cannot break scripts/verify.sh within valid spec rules: tag milestone-N-verified in Git and advance to Milestone N+1 with fresh agent contexts.

# Goal: Agent-Native, Tiered Headless Spreadsheet Engine (Built on IronCalc)

Build a production-grade, MIT/Apache-2.0 Rust + WebAssembly headless spreadsheet engine derived from https://github.com/ironcalc/IronCalc (ironcalc_base), engineered for AI-agent token efficiency, incremental SQLite cell-delta persistence, deterministic formula-lineage auditing, and compile-time capability tiers.

## Hard Rules (Non-Negotiable)
1. **Immutable Upstream Oracle:** Clone IronCalc at a pinned commit into oracle/ironcalc-upstream. Record a SHA-256 manifest of oracle/ironcalc-upstream in scripts/oracle.sha256 in Milestone 1. scripts/verify.sh MUST verify oracle.sha256 first and fail immediately if any file in oracle/ is modified, deleted, or #[ignore]d.
2. **Surgical Core Hooks, Not a Messy Rewrite:** Keep modifications to ironcalc_base minimal (Cargo #[cfg(feature = "...")] gates + exposing the dirty-cell evaluation DAG). Put new capabilities in clean workspace crates (engine-core, engine-digest, engine-lineage, engine-wasm) so upstream IronCalc updates remain mergeable.
3. **Host-Agnostic WASM (wasm32-unknown-unknown):** Do NOT depend on browser window or implicit js_sys::Intl globals inside the core WASM ABI. Pass clock/locale explicitly across the host boundary so the exact same .wasm binary runs inside Cloudflare workerd, Node/Bun, Rivet, and browsers.
4. **No Reward Hacking:** Never weaken assertions, skip upstream conformance tests, or raise byte/token budgets to make scripts/verify.sh pass.

## Milestones (Commit Only When scripts/verify.sh Passes)

### Milestone 1 — Workspace, Locked Oracle, and Differential Harness
- Set up Cargo workspace with oracle/ironcalc-upstream pinned and SHA-verified by scripts/verify.sh.
- Build crates/diff-harness using proptest: generate random multi-sheet workbooks, cell edits, and formula graphs, evaluating them in both untouched oracle and engine-core and asserting bit-identical cell values, types, and Excel error codes (#REF!, #DIV/0!, #VALUE!, #NAME?, #CIRC!).

### Milestone 2 — Incremental Dirty-DAG Diff Hook & SQLite WAL Schema
- Hook the recalculation DAG so every mutation batch returns a deterministic MutationDiff:
  - tx_id, changed_inputs: Vec<CellChange>, recomputed_dependents: Vec<CellChange> (each with stable sheet/row/col ID, before, after, formula_hash).
- Provide a reference SQLite persistence adapter (rusqlite in tests, pure row-delta protocol across WASM ABI) proving incremental cell-delta replay reconstructs 100% identical workbook state without full-workbook blob serialization.

### Milestone 3 — Deterministic <1 ms Audit & Lineage Walker (trace_cell)
- Implement trace_cell(target) -> LineageProof:
  - Walks the Rust formula AST backward to all leaf input cells, returning the formula chain, intermediate evaluated values, and leaf mutation tx_ids.
  - Integrity checks: deterministically detect and flag (a) literal value overrides breaking a contiguous column/row formula pattern (FormulaOverrideDetected), (b) unreferenced orphan numeric rows adjacent to summed ranges, and (c) circular references.
- Add adversarial mutation tests injecting silent formula-to-literal tampering and proving verify_integrity() catches 100% of injected faults.

### Milestone 4 — Token-Minimal Semantic Digest (describe_model) & Scoped Patch API
- Implement describe_model(workbook, token_budget) + apply_semantic_patch(ops):
  - Automatically detect contiguous tables, headers, named ranges, editable input parameters, and shared row/column formula templates (emitting col[Margin] = (col[Price] - col[Cost]) / col[Price] ONCE for N rows instead of dumping N cell formulas).
  - apply_semantic_patch accepts named parameter/table mutations and returns ONLY the MutationDiff of moved KPI/dependent outputs.
- Hard Token Ratchet (via tiktoken-rs o200k_base in cargo test):
  - Build 10 realistic 10,000+ cell multi-sheet fixtures (DCF model, SaaS cohort model, freight tariff matrix, cap table waterfall, inventory ledger).
  - describe_model MUST encode each 10,000+ cell fixture in <= 1,500 tokens while preserving 100% addressability of every input parameter, table column, and output KPI.
  - A patch mutating 3 assumptions on a 10,000-cell fixture MUST return a diff under <= 200 tokens with exact numeric parity against the upstream oracle.

### Milestone 5 — Declarative Capability Tiers (tiers.toml) & WASM Size Ratchets
- Create a tiers.toml build driver compiling feature-sliced .wasm binaries (lto = true, codegen-units = 1, opt-level = "z", wasm-opt -Oz) from the single crate, excluding .xlsx ZIP/XML parsers when xlsx_io = false:
  1. tier0_calc: basic arithmetic, SUM/AVERAGE/MIN/MAX/IF/ROUND (no .xlsx ZIP I/O).
  2. tier1_table: lookups (XLOOKUP, INDEX, MATCH), SUMIFS/COUNTIFS, text/date basics, dynamic array FILTER/SORT/UNIQUE.
  3. tier2_finance: adds financial math (NPV, IRR, XIRR, PMT, PV, FV), LET/LAMBDA.
  4. tier3_full: full ~500-function IronCalc parity + .xlsx import/export.
- Refinement & Promotion Proofs (50,000 proptest cases across all 4 tiers):
  1. Equivalence: for every function enabled in tier_k, tier_k(state, op) == tier3_full(state, op) bit-for-bit.
  2. Clean Exclusion: any function outside tier_k deterministically returns CapabilityNotInstalled { required_tier } (never panics or silently returns 0).
  3. Zero-ETL Promotion: any SQLite WAL state written by tier_k loads directly into tier_{k+1}..tier3_full with zero data migration and identical evaluated values.
- Record compressed .wasm.br byte sizes per tier in a benchmark table and enforce strict monotonic size reduction (tier0 < tier1 < tier2 < tier3).

### Milestone 6 — Scoped MCP Tool Facade Generator & CLI
- Given a workbook + a declarative app.facade.json (mapping 3–8 domain tool names + JSON Schemas onto named input ranges and output KPIs), generate a locked runtime handler that exposes ONLY those domain tools (hiding raw cell-coordinate mutation tools completely).
- Include end-to-end tests proving an external caller operating strictly through the 5 generated domain tools + trace_cell can drive and audit the 10,000-cell DCF and freight-tariff fixtures end to end.

---

# Captain amendments (binding)

## How the loop runs on Capy
- Each role turn is a fresh Capy crew thread started by Noggin (the Captain). That is the "fresh session per milestone turn". Threads run one after another, never two writers at once.
- GATEKEEPER runs on openai/gpt-6.2-astra (high reasoning, Codex plan). BUILDER runs on anthropic/claude-opus-5-5. WORKER is the builder's own subagents on a cheaper model (anthropic/claude-sonnet-5-5 or openai/gpt-6.2-sol), because Cursor models are not available here. The builder integrates and owns everything WORKER produces.
- One branch per milestone, named mN (m1, m2, ...), forked from main. Every role pushes its commits directly to mN. The gatekeeper's first turn of each milestone opens a single draft PR mN -> main with tools.pr.create. No other PRs. Nobody merges: David merges each milestone PR on his word, then milestone-N-verified is tagged on the merge commit.
- Write boundaries are enforced by scripts/check-boundaries.sh, which verify.sh runs. Commits whose subject starts with test( or chore(gate) are gatekeeper commits. Commits whose subject starts with feat( or fix( are builder commits. A commit that touches the other role's paths fails the gate.
- Gatekeeper paths also include .github/ (CI) and docs/contracts/ (the engine API contracts the harness calls).
- Bootstrap exceptions: the repo starts empty, so in M1 the gatekeeper makes one root commit on main (README, licenses, .gitignore, docs/PLAN.md) and writes the initial root Cargo.toml. After M1 the root Cargo.toml belongs to the builder.
- After 2 red-team rounds without a stable gate, Noggin escalates to David instead of running a third round.

## Technical corrections
1. Circular references: IronCalc's error is #CIRC!, not #CYCLE!. The error set is IronCalc's: #REF! #NAME? #VALUE! #DIV/0! #N/A #NUM! #ERROR! #N/IMPL! #SPILL! #CALC! #CIRC! #NULL!.
2. Two copies of IronCalc. oracle/ironcalc-upstream stays pristine and SHA-locked. The builder's patched fork lives at crates/engine-base (builder-owned) with a renamed Cargo package, because Cargo rejects two path packages with the same name and version in one lockfile. The oracle is excluded from the workspace and referenced by path from diff-harness only. If linking both into one binary still fails, the harness runs the oracle as a separate process.
3. M2 is a real build, not a hook. Upstream Model::evaluate() re-evaluates every formula in the workbook (pass and restart loop, base/src/evaluation.rs). It keeps no persistent dirty-cell DAG to expose. Default approach: build the dependency graph in engine-core from parsed ASTs, recalculate only the affected cone through a small per-cell evaluation hook in engine-base, and fall back to a full evaluate for volatile functions and spill-shape changes. The fallback must be rare and visible in MutationDiff.
4. Host-agnostic WASM requires patching the core. Upstream base pulls in js_sys::Math (RAND), js_sys::Date (NOW and TODAY) and inline-JS browser timezone code (base/src/tz/browser_tz.rs) on wasm32-unknown-unknown. engine-base must replace these with host-injected clock, RNG seed and timezone data. The oracle never builds for wasm, so this is allowed.
5. Fixtures belong to the GATEKEEPER, not WORKER. The builder must not author the inputs the token ratchet is measured on. The gatekeeper locks the 10 fixtures in tests/fixtures before M4 implementation starts. Five types are named, so the gatekeeper adds five more realistic ones (for example a three-statement model, a budget vs actuals, a loan amortization book, a payroll register, a pricing calculator).
6. Integrity false positives are budgeted. verify_integrity() must flag 100% of injected faults AND produce zero flags on every untampered fixture. Without the second condition, flagging everything would pass.
7. The trace_cell "<1 ms" target becomes a gate: p99 under 1 ms on the 10k-cell fixtures, native release build, measured over many targets. If shared CI runners are too noisy, CI gates at 5 ms and STATUS.md records the dedicated-run number.
8. The oracle is IronCalc. Matching it proves we did not break IronCalc, not that we match Excel. Excel- or LibreOffice-computed golden values for the fixtures are a later hardening step, outside M1–M6.
