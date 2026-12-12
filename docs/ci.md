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

`tiers` uses the pinned ARM64 tools and the same size ceilings, strict size
ordering and zero-import checks. The runners reuse local Cargo downloads,
not hosted target caches. At `98f9bc6`, all five optimized `.wasm` files and
their Brotli outputs differed between x86_64 and ARM64 with the same pinned
tools. For `tier3_xlsx`, Cargo's Wasm already differed before `wasm-opt`.
Use x86_64 for canonical artifacts, not ARM64 CI artifact hashes.
