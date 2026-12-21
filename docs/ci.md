# Running the milestone gate

For a draft milestone PR, **add the `ci` label** to run the full gate now
and on subsequent pushes. For example, run `gh pr edit 4 --add-label ci`.
Remove the label to skip checks on future draft commits. Marking the PR
ready for review runs the gate without the label.

The gate checks PRs targeting `main` or `m*`. A push to a milestone
branch does not start a second gate. A newer PR run cancels the previous
run for that PR; pushes to `main` are checked directly.

Once this workflow is on the default branch, you can also run **Milestone
gate** from the Actions tab with **Run workflow**. Select the branch you
want to check; this manual run is grouped by branch, not by PR.

Every job, including the `verify` aggregator and optional `protocol-tlc`,
requires `[self-hosted, linux, ARM64, chiselkit-heavy]`. Two runners run
on the MacBook Pro and one on the Mac mini, all in Linux containers in
Colima. If all are busy or offline, jobs queue; there is no GitHub-hosted
fallback. TLC runs only on manual dispatch with `m7_tlc` selected.

Both `evaluator-frames` profiles compare pristine and candidate frames
byte for byte on the same runner, separately for native AArch64 and
cross-compiled x86_64 Linux. See the [M5 tool setup](contracts/m5.md).
They then run the partial-pass leg (`crates/diff-harness/m14/partial`) in
the zero-tier and tier3_full builds of that profile.

`tiers` uses the pinned ARM64 tools and the same size ceilings, strict size
ordering, zero-import and frame checks. It builds at `opt-level=2`, the
production level since the speed build (David Turner, 2026-12-20), which
compiles about 2.5 times longer than `z`; the job's 90-minute limit covers it. The runners reuse local Cargo downloads,
not hosted target caches. At `98f9bc6`, all five optimized `.wasm` files and
their Brotli outputs differed between x86_64 and ARM64 with the same pinned
tools. For `tier3_xlsx`, Cargo's Wasm already differed before `wasm-opt`.
Use x86_64 for canonical artifacts, not ARM64 CI artifact hashes.

`incremental-equivalence` runs `scripts/verify.sh --m13-only`
([contracts/m13.md](contracts/m13.md)). It compares two recalculation
configurations and every replay path over the committed, locked M13 histories
in Node, Bun, native release and native debug, then runs the Worker cold-open
leg in local workerd. It needs the M5 tools and Bun. Its steps run in parallel
(`M13_JOBS`, default `nproc`). Seed exploration runs it nightly with
`M13_SEED=random` and `M13_SCALE=5`.

## Deterministic gate and seed exploration (Noggin 2026-12-14)

The blocking gate is deterministic: the same commit gives the same result on
every run. Every randomized gate step draws its randomness from one seed
variable, and `scripts/seeds.sh` commits a value for each: `M2_SEED` (M2 and,
through it, M3), `M4_SEED`, `M5_SEED`, `M6_SEED`, `M9_SEED` (the fuzz random
phase, the WASM leg's sample and random formulas, the round-one generators),
`M9B_SEED`, `M10_SEED`, `M11_SEED` (the M11 structural mirror and change
batches), `M13_SEED` (the M13 histories) and `PROPTEST_RNG_SEED` (M1's generated workbooks and
every `proptest!` test). `M8_SEED` was already fixed in
`tests/m8/roundtrip.rs`. Every verify script sources `scripts/seeds.sh`, and
a variable already set in the environment wins, so a failing seed replays with
`M9_SEED=<seed> scripts/verify.sh --m9-only`. The blocking workflow
(`verify.yml`) sets none of them, and the per-call time bounds re-run a case
alone before calling it a hang (docs/contracts/m9.md §1), so neither the seed
nor the runner's load changes a verdict. Coverage per run is unchanged: the
same steps run the same number of cases, from the committed seeds.

Fresh seeds run in **Seed exploration** (`.github/workflows/explore.yml`),
which is not part of the milestone gate and never blocks a merge. It runs the
same randomized jobs (parity in both profiles, semantic, tiers, facade,
hardening, whole-column, sessions, usable-grid) nightly at 08:17 UTC and on manual
dispatch, with every seed variable set to `random`. `scripts/seeds.sh` draws
each one and prints it as `exploration seed NAME=VALUE`. The `deep_m5`,
`deep_m6` and `deep_m9` inputs run the long campaigns. Like the gate's manual
run, the schedule and **Run workflow** work once the workflow is on the
default branch.

An exploration failure is a finding, triaged under CREW.md's rules: replay it
with the printed seed, keep it only if a real user or agent will plausibly hit
it (an absurd argument is a known gap, docs/contracts/m9.md §1), take the
Excel divergence route if it is one, and lock a kept finding as a fixed
regression case (a register entry, a fixed book or a case list), so it blocks
from then on through the deterministic gate. A seed is never added to the
gate because it fails, and the committed seed set is never changed to make
the gate pass.

Every Rust toolchain step names an exact release, because a moving channel
changes a gate's answer when the runners update. On 2026-12-24 the runners
moved `stable` from rustc 1.100.1 to 1.101.0. Under 1.101.0, M2's stack-byte
control `three-cell-cycle` gives TRUE instead of `#CIRC!` on AArch64 release,
and `check-m2-native-frames.py` finds `evaluate_node_or_union` 1,048 B against
pristine's 1,064 B on x86_64 release, on main as before. The jobs that said `stable`
(`parity`, `evaluator-frames`, `semantic`) now name 1.100.1, the toolchain of
the last green gate on main; the WebAssembly, facade and other jobs keep
1.99.0. Moving to a new toolchain is a gate change of its own: it must first
make both of those checks hold under it.

`tests/ci_seeds.py` runs with every scope of `scripts/verify.sh`. It checks
that the committed set covers every seed variable a gate step reads, that the
blocking workflow sets none of them and never passes `github.run_id`, that
exploration sets them all to `random`, that every verify script sources the
set and draws no seed of its own, and that sourcing it twice gives the same
seeds, and that every Rust toolchain step names an exact release. Its
controls (a blocking seed from `github.run_id`, a verify script drawing its
own seed, an exploration workflow or a seed set missing a variable, and a
toolchain step on `stable`, on `master` without a version, or naming a
channel) must each fail.

