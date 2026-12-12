# Round four: subscribers and read routes

Run `M4_SEED=73 scripts/verify.sh --m4-only`. For just these checks:

```sh
python3 -B tests/m4/round4_headers.py --seed 73
python3 -B tests/m4/round4_statements.py --seed 73
cargo test --manifest-path crates/diff-harness/m4/candidate/Cargo.toml --test round4_patch
```

The Python fixtures change positions with the seed. Their budgets are advisory:
on `BudgetExceeded` retry with the reported `required`. A successful catalogue
must still locate the authored fields. The tests do not require a particular
number of `p` or `k` entries.

- **Fiscal statement:** `Account | =2026+1`, `Opening balance | 10.1`,
  `Cash | =Opening*3`, with `Opening` naming the balance. Change `Opening` to
  `20.2`. If the catalogue advertises both `Cash` and `Cash / =2026+1`
  for the result, subscribers to **both** indices need the exact upstream
  endpoints. Publishing just one handle, or using the table and the `other`
  commitment, is also valid. Repeat with a text-to-number transition, then
  with nine copied lines. The referee indexes *handles* without discarding
  an earlier index for the same physical cell.
- **Rate card:** `Service | =RateYear`, `Site visit | =47.25*2`. Locate the
  identifier and fee under the authored headings. Compare a literal year, a
  defined-name year, a linked-sheet year, and a clock heading. The upstream
  and candidate state commitments include the raw formulas and binary64 bits.
- **Shift log:** `Total hours | =SUM(B3:B3)`, `Worker | Hours worked`,
  `M. Ortiz | 7.25`. Inserting a blank row below the summary changes only
  the layout, not what the fields mean.
- **Inventory:** `Cycle count` above `17`, no other columns. Even a two-cell
  workbook needs a read route.
- **Repeated inputs:** two separated rows headed `Net`. A caller can edit an
  issued unique `p` for either without changing the other. Add a third row
  whose *authored* label is `Net @B4`, matching the first cell's generated
  spelling. A fallback must still distinguish the fields; an ambiguous
  `p` is not a read route.
- **Persistence:** append a sheet between successful and refused descriptions;
  check old and new handles separately. Check named offsets, atomic
  rejection, successive transaction IDs and all ordered SQLite operations
  on close/reopen, including an empty patch. Runtime schema-name changes
  and sheet rename/delete/reorder are not M4 mutation APIs.
