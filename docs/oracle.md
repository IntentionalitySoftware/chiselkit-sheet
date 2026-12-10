# Locked IronCalc oracle

[`oracle/PINNED`](../oracle/PINNED) names the commit in [IronCalc](https://github.com/ironcalc/IronCalc). The vendored files are unmodified Git blobs: `base/`, `xlsx/`, `bindings/`, root Cargo manifests, both licenses, `.gitattributes`, and `README.md`. The lockfile and all five member crates are needed to resolve the upstream workspace without rewriting its manifest. Third-party notices for locale data are under `base/`.

The oracle does not include upstream’s webapp, docs, assets, locale/language data generators, or repository tooling; none is needed to compile the native base test suite. Generated locale/language data used by the binary are in `base/`. No oracle files are generated during verification: Cargo uses the repository’s `target/`, not `oracle/`.

`scripts/verify.sh` recreates a sorted manifest of the whole `oracle/` directory before invoking Git or Cargo. New, missing or changed files, or non-regular nodes such as symlinks, fail the gate. It then runs the branch boundary check and `cargo test --locked -p ironcalc_base` in the upstream workspace, including doctests. Tests ignored by upstream remain as shipped; the checksum protects those annotations as well.

Run `scripts/verify.sh` from a full Git checkout on Linux with Rust, Bash and GNU coreutils/findutils. The boundary check compares **each commit**, not just the final diff, to its first parent; deletions and both sides of renames count. It examines `origin/main..HEAD` (local `main` if no remote-tracking ref exists). Use `test(` or `chore(gate)` for gate work, `feat(` or `fix(` for builder work. The initial M1 gate may add the root `Cargo.toml`; later gate commits may not edit it.

The differential runs use 64 generated cases by default. For a deeper run after `engine-core` lands, use `PROPTEST_CASES=4096 scripts/verify.sh`. These tests compare with IronCalc on native Rust, not with Excel. See [the engine API contract](contracts/m1.md) for the tested operations.
