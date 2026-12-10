# M2 parity regressions

`redteam.regressions.scenarios()` always yields the CHIS-7 cold-entry variant
and all 22 full CHIS-9 generated histories. This is **in addition to** the
ordinary CI/deep randomized histories. Decreasing `M2_CASES` or changing
`M2_SEED` does not deselect any regression.

## CHIS-9 generated histories

Each pair below selects `cycle_histories.generated(seed, index)` from
`ba97899`, not a minimized edit sequence. Each input starts with a fresh
workbook, and all 16 batches run through the same oracle, candidate, diff
and SQLite replay checks as other histories. The last column is historical
debug evidence, **not** a frozen value oracle or an expected failure: the
gate compares candidate to upstream in the same build profile.

| Source | Seed | Indices (zero-based) | First divergent batches at ba97899 (one-based, in index order) |
| --- | ---: | --- | --- |
| Deep | 718913 | 108, 152, 160, 212 | 13, 7, 15, 9 |
| Deep | 718921 | 14 | 13 |
| Deep | 718927 | 11, 151, 171, 192 | 10, 15, 6, 15 |
| Deep | 942071 | 10, 46, 84, 125, 177, 246 | 3, 9, 7, 11, 13, 14 |
| Deep | 942073 | 85, 172, 213 | 5, 13, 3 |
| Deep | 942079 | 20, 139, 157 | 11, 11, 2 |
| CI push | 515069246004310452 | 1 | 13 |

From the repository root, replay any original history (e.g. the CI witness)
without running the deep campaign:

```sh
python3 -B tests/m2/gate.py --history multisheet-cycle-walk-515069246004310452-1
```

For the recorded minimal versions and per-profile observations see the
CHIS-9 handoff `handoffs/sheet/m2-round2-values.jsonl`. Its 22 rows identify
the above pairs; reductions are diagnostics, not substitutes for the inputs
that originally failed.

## Earlier witnesses

CHIS-7 reported the same fixed failures across its CI-sized and deep runs,
not additional failing random indices. Its seven value failures remain
mandatory through the existing suites:

| Source | Mandatory case |
| --- | --- |
| `transactions` | `cycle-entry-from-earlier-dependent` |
| `references` | `authored-rand-sites-in-lambda` |
| `spills` | `spill-append-mid-batch-changes-owner` |
| `spills` | `spill-error-element-is-not-a-blocked-array` |
| `spills` | `spill-recover-after-clearing-circular-peer` |
| `spills` | `spill-competitor-settles-on-next-evaluation` |
| `spills` | `spill-unchanged-blocked-rewrite-changes-next-fallback` |

`cold-cycle-entry-from-earlier-dependent` additionally installs all four
final formulas together, the other CHIS-7 reproduction. Its C1 must be
boolean TRUE while A1, B1 and D1 are `#CIRC!`.

The CHIS-8 builder reported nine intermediate fuzzer mismatches, fixed before
round 2. `m2fuzz-regressions.jsonl` freezes the unminimized authored inputs,
clocks and seeds from `handoffs/sheet/m2fuzz.py --seed S --case K`:
7/{389, 823, 1459, 1829, 2079, 2432}, 11/2788, 17/867 and 37/2155.
They now run in both profiles.

## CHIS-13

Both failing rotating histories (lazy-reader seeds 942073 and
3136919394231621152) always run, alongside a fresh seeded walk. The full
suite also includes `three-cell-cycle` and `abs-iferror-chain`, where debug
and release can disagree upstream. Reproduce a same-profile comparison with:

```sh
python3 -B tests/m2/gate.py --profile release --history three-cell-cycle
python3 -B tests/m2/gate.py --profile debug --history lazy-reader-walk-942073
```
