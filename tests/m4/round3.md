# M4 round three: a handle must describe the right business cell

Run `M4_SEED=73 scripts/verify.sh --m4-only`. The `round3_*.py` programs
also run separately with `--seed 73`; `--already-built` reuses the oracle and
candidate from the matching `M4_PROFILE` (default `release`). All numerical
comparisons use pristine IronCalc first. Token limits apply to the actual
wire strings, not an estimate from handle counts.

The [amended contract](../../docs/contracts/m4.md) separates read handles
from write authority. `t` is never a write route; the positive KPI and column
replays now use fixed names. The receipt repro tests both the absence and
presence of the declaration. All four round-three scripts support `--oracle-only`.

## Historical findings and expectations before the amendment

* **Extents.** A one-receipt register has a separately named `ReceiptRows`
  range. After a blank row, a footnote gives the retention period in years.
  With just the note text, updating the last receipt works. With a named
  `RetentionYears = 7` beside the same note, `e7332cf` advertises the
  retention period as the last `Pallet count`. Updating the last receipt to
  8 moves the retention-in-months KPI, unlike the oracle edit of the actual
  receipt. On ordinary 2×2 registers at the grid origin and at XFD1048576,
  the gate independently checks all four `t` and `n` corners, the exact `p`
  and `k` writes, rejection of bad indices and unchanged state/transaction
  after a valid prefix plus an invalid operation.
* **Computed headers.** The lease roll `Lease ID | 2022 | =B1+1` over
  `LC-3901 | 1201 | =B2+250` loses even its literal identifier column.
  Changing only the escalated rent to 1451 restores the table. The four-cell
  `Lease ID | =YEAR(TODAY())` over `LC-3901 | 1451` also loses its columns;
  changing only that header to 2023 (the oracle's fixed-clock value) restores
  them. At 52 leases plus an unrelated archive, seed 73's complete reference
  is 195 tokens; the engine refuses 1,500 (diagnostic wire: 1,653). In
  contrast the *larger* 3,333-lease portfolio works. A scalar rent-review
  panel is a separate passing control, not a table by fiat.
* **Three-assumption diff.** A live manifest has one open consignment per
  destination, a numeric consignment number and weight, and a line charge.
  The workbook also has over 2,000 historical freight records. All three
  drivers are edited; charges are ordinary dependent data, not individually
  declared business KPIs. At seed 73, the 18-stop book returns 931 digest /
  **342 diff** tokens (complete reference 223 / 58). Full workbook state
  and detailed binary64 endpoints match: it is a wire-budget defect, not
  bad arithmetic. `round3_freight.py --seed 73 --stops 9` passes with 198
  diff tokens; `--stops 10` returns 214 (reference 59). No individual
  dependent change is discarded by the compact reference: the count and
  commitment cover them.
* **Statement handle cap.** The 119- and 120-value monthly financial
  statements at seed 73 reject a feasible 127-token catalogue. The
  diagnostic wires are 1,533 and 1,545 tokens; at 121 values the engine
  drops the optional scalar entries and fits in 110. All three references
  preserve the complete table fields and templates. A short-label 121-value
  statement and `Scope 1/2/3 emissions` stay addressable and pass, despite
  losing row-level sugar.
* **One consignment and a total.** With the total immediately *above* the
  headers, the `Waybill` identifier is unreachable and three other fields
  resolve only under column-letter labels instead of their actual headings.
  Move the total immediately below the record, and all 15 tested fields
  (including archive controls) are reachable. `round3_statements.py
  --small --family top_total` isolates the ten-cell book without the archive.

Omitting optional row-level `p/k` entries is not itself a round-three
failure when `t` still exposes the right cells under the right headers and
the wire fits. Unknown or ambiguous business layouts should not be repaired
by matching these strings or special-casing their coordinates.
