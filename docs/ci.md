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

The debug and release `parity` jobs and the `semantic` job share two
self-hosted Linux ARM64 runners on the MBP (`chiselkit-heavy`). If both
are busy or offline, these jobs queue. The `verify` aggregator stays on
GitHub-hosted `ubuntu-latest`.

On M5, both `evaluator-frames` profiles stay on hosted x86_64 for the
native frame-size comparison. `tiers` also stays there: at `98f9bc6`,
all five optimized `.wasm` files and their Brotli outputs differed between
x86_64 and ARM64 with the same pinned tools. For `tier3_xlsx`, Cargo's
Wasm already differed before `wasm-opt`. Use x86_64 for canonical artifacts.
