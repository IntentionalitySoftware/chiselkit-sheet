# Locked M3/M4 workbooks

These are synthetic, populated models, not Excel exports. Every file records **raw inputs** rather than cached or expected values. The pinned upstream evaluates them. A validation run does not rewrite any files:

```sh
python3 scripts/generate-m3-fixtures.py --check
(cd tests/fixtures && sha256sum -c SHA256SUMS)
```

The gatekeeper alone may update the lock: edit `scripts/fixture_models/models.py` or `scripts/generate-m3-fixtures.py`, then run `python3 scripts/generate-m3-fixtures.py`. The generator uses integer/decimal input strings and field-keyed BLAKE2s draws; it does not need a network connection, wall clock, locale, RNG, workbook library, or Python package install.

## Loading and addressing

`sheets` is an ordered list of `[stableId, name]`, starting with the existing `Sheet1` (ID 1). Create the remaining tabs with their stated IDs, then install workbook-scoped `names` (`[name, absoluteA1Expression]`, **no** leading `=`). Enter the raw `cells` in one initial batch. Each is `[sheetId, row, col, rawString]`; row and column are **1-based**. A missing coordinate is blank. `targets` is an ordered sample of formula coordinates, covering portfolio KPIs, live scenario selectors, cross-sheet sensitivity quotes and individual records, including the edges of the data. Whole-portfolio targets can have thousands of distinct ancestors; they are not interchangeable with the bounded detail-row targets.

| Filename stem | Unit of detail (sheet 3) | Outputs and sensitivity (sheet 4) |
| --- | --- | --- |
| `dcf` | Infrastructure project | Five years of projected FCFF plus a discounted terminal value; WACC sensitivity |
| `saas-cohort` | Acquisition month × channel | Retained logos, ARPA, MRR, ARR and CAC payback; vintage age curves |
| `freight-tariff` | Origin × destination route | Tolls, line haul, handling, minimum tariff and per-tonne quote; fuel surcharge matrix |
| `cap-table-waterfall` | Issuance lot and class | Participating preferred paid pari passu, then residual share and withholding; exit cases |
| `inventory-ledger` | SKU × distribution center | Opening stock, receipts, issues, weighted cost, closing value and replenishment; coverage by lead time |
| `three-statement` | Operating affiliate | Income feeds cash flow and closing equity; noncash D&A, capital additions and receivables bridge to a balanced closing balance sheet; tax scenarios |
| `budget-vs-actuals` | Cost center × GL code | USD operating spend and a volume / local rate / currency variance bridge; FX scenarios |
| `loan-amortization` | Installment note | Level payment split into interest and principal, extra principal and credit reserve; scheduled balance curve |
| `payroll-register` | Employee × pay group | Biweekly wages, pretax deductions, withholding, take-home pay and employer burden; overtime scenarios |
| `pricing-calculator` | Quote line | Realized price, scrap, shipping, commission and contribution; discount sensitivity |

`Sheet1` carries the KPI panel. `Drivers` (ID 2) contains editable, globally named assumptions starting at B4; the final two select the column of a live `OFFSET` and the text address of an `INDIRECT`. In every workbook the 1,000-row detail ledger starts at A4 of sheet 3. Sheet 4 is a sensitivity matrix over 16 real records × 12 numeric cases. For `three-statement`, sheets 5 and 6 additionally carry the cash flow and balance sheet.

## Repeatable tamper sites

The conventions below hold **independently for every file**. Use a separate scenario or one additional multi-edit transaction. Do not modify the lock files.

| Fault | Address `[sheet,row,col]` | Edit |
| --- | --- | --- |
| Vertical override | `[3,24,6]` | Replace the stored F24 formula with its **current oracle numeric value**, leaving F23/F25 intact. |
| Horizontal override | `[4,4,7]` | Replace G4 in the sensitivity row with its current numeric value; F4/H4 remain copied formulas. |
| Orphan | `[3,1004,2]` | Insert a new numeric literal into previously blank B1004; `Sheet1!B3` sums precisely B4:B1003 of sheet 3. |
| Two-node SCC | `[1,10,8]`, `[1,10,9]` | Enter `=I10` and `=H10` in the same transaction. Neither address previously has readers. |

These are known positive controls, not an exhaustive definition of an integrity fault. They are not supplied to the engine as detection hints.
