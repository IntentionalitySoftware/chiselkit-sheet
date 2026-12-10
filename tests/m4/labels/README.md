# Semantic label locks

Each `.json` file is the answer key for the unmodified workbook with the same
basename in `tests/fixtures/`. The generator checks those keys before yielding
any variants; it never sends the keys to the engine. Coordinates are one-based
and use stable sheet IDs, **not** tab positions.

| Key | Row |
| --- | --- |
| `inputs` | `[label,sheet,row,column]` for each globally named scalar, plus the two literal opening balances in the three-statement book |
| `kpis` | `[label,sheet,row,column]` for every summary-panel formula, plus every cash-flow and opening/closing balance-sheet formula |
| `tables` | `[sheet,header_row,first_column,last_data_row,headers]`; headers are authored strings in physical order, including the exact decimal spellings of numeric sensitivity ticks |
| `templates` | `[sheet,first_row,first_column,last_row,last_column,first_authored_formula]` for each disjoint maximal copied rectangle, inclusive at both ends |
| `triple` | `[sheet,row,column,new_input_string]` for three simultaneous assumption edits |

Tables cover the assumptions registry, principal detail ledger, and sensitivity
matrix in every book. The three-statement book also labels the account table on
the balance sheet (its internal blank line separates assets from liabilities).
An account cell's label combines the exact row and column titles with ` / `.
Singleton formulas remain addressable as cells or KPIs, not shared templates.
The DCF forecast-year block is a single two-dimensional template. Each
sensitivity matrix is another; the balance sheet has three horizontal copies.

`fixtures.cases(seed, variants)` yields the locked book followed by the requested
number of seeded layouts for each family. Variants are generated in memory, with
fresh business records, unrelated tab aliases, independently assigned IDs/order
and layout offsets, new titles, KPI labels, headers, driver aliases and ranges.
Every scenario formula in a variant applies that workbook's seeded calibration
coefficient to the original sensitivity result. Its named `ExposureBand` ledger
column is used by the first summary subtotal. A second name, `InputWindow`,
spans a 2×2 editable rectangle; the patch gate addresses each corner by offset
from that name. The three-statement triple changes opening debt and
the two live scenario selectors; it does not change affiliate calculations.

To intentionally regenerate **only** the label locks after reviewing an authoring
change: `python3 -B tests/m4/fixtures.py --write-labels`. The fixture tests
independently check table boundaries, every input/KPI label, and the full copied
formula partition.
