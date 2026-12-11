# M4 detector round two

Run `python3 -B tests/m4/round2_detection.py --seed 73`. Add `--already-built`
to use the native binaries from the gate (same `M4_PROFILE` and
`CARGO_TARGET_DIR`); add `--small --family ledger_footnote` for an isolated
reproducer. `--variants 2` also runs seed 74; `--oracle-only` freezes and
tokenizes every reference without starting the candidate.

For each book, the oracle evaluates its initial state and direct edits to
every name, parameter, KPI and **every record offset in every table column**.
The runs use round one's state/diff referee, grounded copy classes, six-array
comparison, separate coverage batches and independent `o200k_base` counter.
Oracle snapshots and feasible 1,500/200-token reference wires come first.
The candidate sees cells, schema, budgets and semantic edits, never the
expected labels or oracle addresses. Except in `--small` mode, all books have
at least 10,000 distinct authored cells. The customer ledger supplies its own
load; the others share round one's historical freight ledger.

**Amended gate:** on each family the `k`/`t` keys remain read routes, not
authorization. Round one's paired runs preserve the original left-hand-side
and right-hand-side edits against IronCalc, using `n` for the positive
KPI/column replay. The footnote-offset negative still rejects and must not
consume a tx. `single_panel` still requires each exact KPI to be discoverable.
For `sparse_text` and `paired_panel`, only the *shape* comparison is advisory:
losing an authored field, reporting the wrong business label, exceeding a
budget or violating write safety/parity is a hard failure. The unlabelled
middle field needs a unique route but not an invented particular spelling.

## Reproduced on aeaa2da

Ranked by consequence. Counts are total authored cells (small / full) at seed
73, including five common cells for three named drivers and a budget KPI.

| Family | Cells | Result |
| --- | ---: | --- |
| `ledger_footnote` | 10 / 10,062 | **Wrong write commits.** One receipt, a blank row and `Note: pallet counts exclude empty containers.` The only valid offset is 0; offset 2 commits `RC-999999` to the footnote. The entire resulting state equals a separate pristine-oracle direct overwrite. Full book: offsets 0–6 are records, offset 13 overwrites row 27. |
| `customer_ledger` | 17 / 10,045 | **Describe refuses a feasible 10k book.** Repeated plain customer names, distinct tickets, crate counts, copied charges; no per-record `p/k`. Reference digest/triple **172/60 tokens**. `describe(1500)` rejects. In a diagnostic `describe(500000)`, the returned wire has **5,021 parameters, 2,510 KPIs, 110,128 tokens**. Two small invoices to the same customer invent four parameters and two KPIs with repeated durable keys. |
| `digit_statement` | 14 / 10,040 | **Real assumptions and KPIs disappear.** `Account / Opening / Closing`, rows for `Cash` and `IFRS 16 lease liability`. Small book loses both opening and both closing handles, including `Cash / Opening`. The valid `p` edit rejects. |
| `year_formula` | 11 / 10,054 | **Entire table loses addressability.** `SKU / 2027 / =K3+1` over one inventory record: the last header computes the next year, yet no `t` on this sheet survives, even for literal `SKU`. The expected year-column key is its authored spelling, not its computed display text. |

One-cell contrasts on the small seed-73 books passed full describe, grounded
edits and oracle diffs on the same candidate: remove the footnote; append a
digit to **one** customer name; spell `16` as `sixteen` in the one statement
line; or replace the year formula with its evaluated literal. These contrasts
isolate the classifier changes; they are not proposed user workarounds.

## Historical scope controls (pre-amendment results)

* `single_panel` (9 / 10,044): a headerless summary with exactly one authored
  label and one calculated result per row **passes**, including direct edits
  via the exact two KPI labels. This is a hard control.
* `sparse_text` (13 / 10,024): `Requester / "" / Reviewer` is a sparse field
  row over a complete row of names and sites. The candidate promotes the first
  record to headers and splits the register. Two separated captions over
  side-by-side all-text blocks are also possible without field metadata.
  This reports the mismatch against the author's labelled register without
  requiring an unmarked field row to outrank captions.
* `paired_panel` (13 / 10,043): two adjacent `[label, formula]` pairs per row.
  Under the author's reading there are four KPIs with four explicit labels.
  The candidate instead emits `Gross billings / G`-style column-letter labels
  and treats the second label as editable input. The wire does not specify
  how to separate undelimited panels or name several results sharing a row;
  the comparison is advisory. No invented suffix is a required label.

On release, seeds 73–74 gave **8 hard failures / 14 books**, plus four
advisory differences. All 14 reference books passed IronCalc and token
feasibility (maxima **293 digest / 104 triple**). In small mode, seeds 73–75
gave 12 hard failures, six advisory differences and three passing single
panels. Layout mismatches in the two advisory families do not affect the
exit status.
