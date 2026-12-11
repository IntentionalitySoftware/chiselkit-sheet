# M4 detection red team

`python3 -B tests/m4/red_detection.py --seed 73` builds and runs the native
M4 oracle, tokenizer and candidate harnesses. Omit the seed for a fresh run;
`--variants 2` tries two layouts per family. To reproduce a defect without
the historical ledger, add e.g. `--family spill_ledger --small`.

Every regular book has ≥10,000 distinct authored cells across a shuffled
four-sheet schema (the required `(1,"Sheet1")` tab stays first). Families
vary coordinates, stable IDs, tab names, amounts and dimensions. A historical
freight ledger supplies the background where the feature under test is small.
All expected handles and direct writes come from construction. Before
starting the candidate, pristine IronCalc must evaluate the book **and all
coverage batches** without errors; a compact reference catalogue and
three-driver diff must fit their respective 1,500/200 token ceilings.

The checker compares all six catalogue arrays, including extras, and measures
the actual returned wire. Its three-driver transaction must move the budget
KPI. The original schema is graded first, without helping inference by supplying
the author’s extents. Every `n` and `p` remains writable. Unbacked `k` and
both ends of each uniquely issued `t` column must reject a valid prefix plus
that operation with `UndeclaredExtent`, unchanged state and no consumed tx.
The same physical sentinel edits to **every KPI and every offset of every
column** are replayed via fixed `with_schema` ranges on a second book. Both
schemas must produce identical pristine-oracle snapshots. All within-batch
sentinels, batch boundaries, whole-state and diff comparisons remain intact;
both returned catalogues and three-assumption diffs are token-counted.

| Family | Expected catalogue |
| --- | --- |
| `formula_header`, `formula_header_budget` | Last column's authored formula is its unique header. Literal neighbour columns remain addressable; the latter family has enough rows to distinguish per-row output from a compact table. |
| `blank_header` | One intentionally unlabelled middle field with unique header `""`. No generated English name. Even callers who never address this field need the other two headers. |
| `multirow_header` | A one-cell report caption above the complete field row is not a record field; actual field names are already unique without concatenation. |
| `ledger_vote`, `statement_vote` | Different per-invoice charges do not turn transactions into statement KPIs. Conversely, every closing balance in an opening/closing statement is still an output when calculated by the same copied revaluation formula. |
| `multi_gap_totals` | Two or more empty rows before “Total assets” do not terminate the statement. Opening and closing totals carry the original column labels. |
| `touching_tables`, `side_by_side` | Distinct registers with different record/column identities. The former share a diagonal corner only; the latter have independent captions, field rows and record counts. No columns have duplicate headers. |
| `transposed_statement` | The two balance periods run down, accounts across. Row/column labels follow the physical layout; no invented row-oriented wire shape. |
| `sparse_inputs` | Nonadjacent named scalar assumptions, including on unusual tab names. Preserve every schema expression and exact durable label. |
| `wide_ledger`, `long_ledger` | One table, not a list of thousands of handles. Respect offsets across column `Z` and row 3,300. |
| `spill_ledger` | Two `SEQUENCE` anchors populate all rows of a two-column register. Spill children count toward its bounds but are not authored formula templates. The fixed-name replay replaces anchors before overwriting children, not arbitrary protected children of a live spill. |
| `template_hole`, `penultimate_override` | One literal negotiated quote in a sensitivity grid. Any disjoint, lossless tiling of the copied cells by non-singleton translated rectangles/runs is accepted; there is no preferred orientation or greedy ordering. Never cover the quote, drop another copied cell, or change an anchor. The penultimate-row override leaves a valid complete tiling but can strand one cell in a greedy partition. |
| `centre_quote` (round 2) | The centre of a 3×3 price matrix has a negotiated quote. Four dominoes cover all eight translated formulas. Check coverage, not whether the candidate uses those particular dominoes. |

These cases do not infer semantics for indistinguishable adjacent tables,
duplicate empty headers, an arbitrary hierarchy of merged titles, or a
purely transposed record API. The ABI has neither a separate display string
for formula headers nor a distinct handle for repeated header spellings.
