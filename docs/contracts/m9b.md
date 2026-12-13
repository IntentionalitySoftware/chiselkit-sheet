# M9b: bounded whole-column and whole-row operands (DAV-98)

A follow-up to M9 (main e435ba4, tag milestone-9-verified). An operator,
comparison or unary minus over a whole column (`A:A`) or whole row (`1:1`),
and a function argument that takes one directly (`SUMPRODUCT(A:A,B:B)`,
`IF(A:A>2,B:B)`), materializes all 1,048,576 rows (or 16,384 columns).
`SUM(Data!A:A*2)` over five rows grows the production Worker's WASM memory from
2 MiB to 111 MiB in local workerd, and a 10,000-row sales book with the
summary formulas below grows to 271 MiB. Cloudflare's isolate limit is 128 MB.
CHIS-88 measured 215 MiB on a shared instance.

The fix bounds these operands to the used range, as M8 bounded VLOOKUP and M9
§6.6 bounded MATCH. **Values stay exactly pristine's**, including the cases
where the virtual blank rows past the used range change the answer. A bounded
path must account for those rows (an operator applied to a blank, with its
multiplicity) or fall back to the unbounded evaluation. Excel is the
correctness target, and pristine IronCalc parity is the regression oracle for
what the fork changes (CREW.md).

Realism rule (CREW.md): the gate only uses formulas that real users and agents
write over whole columns and rows. It covers sums, products, filters,
counts, conditional averages, lookups over computed columns, and
the column-times-row broadcast.

## 1. Value parity with pristine (`tests/m9b/parity.py`)

**Books.** Each book is a single sheet, Sheet1. There are two kinds:

* **Column books** keep their data in `A:D`. Formulas go in row 1 of `H`, `K`, `N`, and so on, three columns apart so that a 2-column FILTER spill never meets the next formula.
* **Row books** keep their data in rows `1:4`. Formulas go in column A of rows 7, 10, 13, and so on.

Data is sparse:

* Each line ends at 1 to 600 rows, with 25-100% density, so blanks fall inside the used range. Some lines are left empty.
* Values are mostly numbers: integers, decimals, `0`, `=ROW()`, and `'5` (a number stored as text). Text keys come next: `East`, `x`, `3 apples`. Then `=""`, booleans, and a few errors: `=1/0` and `=NA()`.
* `=SEQUENCE(k)` spills extend the used range past the last typed cell.
* Sometimes a cell sits on the sheet's last row (1,048,576) or last column (XFD).

**Formulas.** Each book has 3-6 formulas drawn from 55 templates. In each template:

* X is a whole line, sometimes written `$A:$A`, `Sheet1!A:A` or two lines wide (`A:B`).
* Y is another whole line, a scalar, or a bounded slice of a line.
* The templates cover:
  * the operators `* + - / ^ & %`, the six comparisons and unary minus;
  * the wrappers `SUM`, `SUMPRODUCT` (product and comma forms), `COUNT`, `COUNTA`, `COUNTIF`, `AVERAGE`, `MAX`, `MIN`, `OR`, `AND`;
  * `AVERAGE/MAX/SUM(IF(...))`, `IFERROR`, `ISNUMBER`, `LEN`, `N`;
  * `FILTER` (spilled, or wrapped in `ROWS`/`COLUMNS`), `ROWS`/`COLUMNS` of the result itself, `INDEX`/`MATCH` over a computed column, and `UNIQUE`.
* No template spills a whole column at top level, because nobody writes `=A:A*2` into a cell.
* There are 21 fixed books. They include the brief's cases: `COUNTIF(A:A*1,0)`, `SUM(--(A:A=""))`, `ROWS(A:A*1)`, `SUM(A:A*2)`, `SUM(A:A*B:B)`, `SUMPRODUCT((A:A="x")*B:B)`, `COUNT(A:A>0)` and the `1:1` forms. They also cover:
  * an empty column;
  * data on the last row or column;
  * a spill that extends the used range;
  * mismatched operand sizes (`A:A*B1:B2`);
  * headers and errors in the data.
* By default there are 60 generated books, seeded from `M9B_SEED` (`M9B_BOOKS` overrides the count).

**Grading.** Every cell a formula writes, its value and its spill, must equal
pristine IronCalc on the same target. The pristine side is
`crates/diff-harness/m9` with the M9 oracle-side cut (`cut = true`).
`m8-native` is graded against the native driver, and the production
`tier3_xlsx.wasm` on Node against the pristine WASM driver. The candidate
runs through the session API, one process per book, under 4 GiB and the 30 s
M9 hang ceiling. Parity is not a speed target. Data goes in 500-edit batches
and the formulas in the last batch. Each formula's area is read separately,
within the 10,000-cell read limit.

**M9 count rule.** M9 changed COUNT over an array to count the array's numbers, as Excel does (in the pinned
`count_and_average.rs`). Pristine counts none, so `COUNT({1,2,3})` is 0 there. The oracle copy of a
top-level single-argument `COUNT(x)` is therefore `SUMPRODUCT(--ISNUMBER(x))`, which pristine
evaluates the way Excel evaluates COUNT. No other fork change reaches these templates.

**Controls (oracle phase, run first).**

* Pristine must answer every book on both targets, with no trap or hang, and every formula must write a value.
* **Naive clip.** Each book is evaluated again in pristine with every whole-column or whole-row reference cut to the data's used range. That is the bounded path that ignores the virtual blank rows. It must disagree with pristine on every fixed book marked `virtual` and on at least 25% of the generated books. At lock it disagrees on about 30% of generated books.
* **Grader.** Pristine graded against itself passes, and one changed cell fails.

## 2. Memory bound (`tests/m9b/memory.py`)

Linear memory is measured on two hosts. WASM memory only grows, so each reading is the instance's high-water mark.

* **Production session WASM on Node** (`tests/m9/durable/memory.mjs`), one fresh instance per formula:
  * Column formulas run over `A1:A5` = 1..5 with `B2` = 10 and `B4` = 3: `SUM(A:A*2)`, `SUM(A:A*B:B)`, `SUMPRODUCT((A:A>2)*B:B)`, `SUMPRODUCT(A:A,B:B)`, `COUNT(A:A>0)`, `SUM(--(A:A=3))`, `SUM(-A:A)`, `AVERAGE(IF(A:A>2,B:B))`, and `MAX(IF(B:B>0,A:A))`.
  * Row formulas are three `1:1`/`2:2` forms: `SUM(1:1*2)`, `SUMPRODUCT(1:1*2:2)` and `SUMPRODUCT(--(1:1>2),2:2)`.
  * Every gated formula is one whose value the blank rows past the used range cannot change. Where they can change it (`COUNTIF(A:A*1,0)`, `SUM(--(A:A=""))`, `ROWS(A:A*1)`, `AVERAGE(A:A*1)`), the brief lets a bounded path fall back to the unbounded evaluation. Those forms are graded for value by parity and not for memory.
  * Each formula must answer pristine's value and use **at most 16 MiB more than its bounded twin**, which is the same formula over `A1:A5`/`A1:E1`. This is the M9 §6.6 slack.
* **Hosted Worker in local workerd.** This is the unmodified production Worker under `tests/m9/trap-entry.mjs`, generated and served as in `tests/m9/durable`. Deployed Cloudflare is never required. After load and one read, a book's linear memory must stay **within its bounded twin + 16 MiB and at most 64 MiB**. That leaves at least 64 MB of the 128 MB isolate for the JS heap and the runtime. Every output must equal pristine, computed from single-sheet equivalents of the book.
  * **five**: `Data!A1:A5` = 1..5 with `SUM(Data!A:A*2)` = 30, plus `SUM(Data!A:A*Data!1:1)`. That product is 1,048,576 × 16,384 elements, past M9's 1E6 broadcast cap (§1, ruling 3), so it must stay `#ERROR!` whatever the used range. Bounding the operands must not turn it into a value.
  * **sales10k**: a 10,000-row ledger on `Data` (Date, Region, Product, Qty, Price, Amount = `=D*E`, with a header row) and a 36-month `Inputs` sheet (rows 2 and 3). Its Sheet1 summary holds:
    * `SUM(Data!D:D*Data!E:E)`
    * `SUMPRODUCT(Data!D:D,Data!E:E)`
    * `SUMPRODUCT((Data!B:B="East")*Data!F:F)`
    * `SUMPRODUCT((Data!B:B="West")*(Data!D:D>20)*Data!F:F)`
    * `SUM(--(Data!B:B="North"))`
    * `COUNT(Data!D:D>0)`
    * `AVERAGE(IF(Data!B:B="South",Data!F:F))`
    * `MAX(IF(Data!C:C="Gizmo",Data!F:F))`
    * `SUM(Data!F:F*0.9)`
    * `SUMPRODUCT(Inputs!2:2*Inputs!3:3)`
    * `SUM(Inputs!2:2*1.1)`

**Controls (oracle phase, run first).**

* **Pristine's own WASM driver** (`tests/m9b/pristine_memory.mjs`) evaluates `SUM(A:A*2)` over five rows. It must answer 30 and grow past its twin + 16 MiB. At lock it grows to 110 MiB against a 2 MiB twin: the unbounded behaviour the bound refuses.
* **Hosted materializing book.** In workerd, `SUM(SEQUENCE(1000000)*2)` must answer 1,000,000 × 1,000,001 and grow past the hosted bound. At lock it grows to 94 MiB against a 2 MiB twin. This proves the hosted measurement sees a column-sized array. `SEQUENCE(ROWS(A:A))` is `#ERROR!` under M9's 1E6 cap, so 1,000,000 rows stand in for the column.

## 3. Pins

Fork changes in `crates/engine-base` count only once they are pinned, as in M9 §4.
`scripts/check-m2-evaluator.py` has two empty lists for M9b:

* `M9B_PATCHES`: path → full pristine SHA-256 and patched SHA-256.
* `M9B_NEW_FILES`: path → SHA-256.

The builder proposes each path with both hashes and the diff. The gatekeeper
reviews the diff and pins it. An M9b pin replaces the M9 or M8 pin of its
path, because the patched bytes build on them. Every other path keeps its M9
pin. The negative controls (`m9b_controls`) check that:

* the M9-pinned bytes fail once an M9b pin exists;
* the M9b bytes fail without their pin;
* an extra edit, unchanged bytes, changed upstream bytes and the wrong path all fail;
* a new file needs its own M9b pin.

## Running the gate

```sh
rustup target add wasm32-unknown-unknown
scripts/install-m5-wasm-tools.sh "$HOME/.cache/sheet-m5-tools"
export PATH="$HOME/.cache/sheet-m5-tools/bin:$PATH"
scripts/verify.sh --m9b-only          # controls, then the candidate steps
scripts/verify.sh --m9b-oracle-only   # controls only
```

`scripts/verify-m9b.sh` runs, in order:

1. the pin check;
2. both oracle phases;
3. `tests/m9/build.py`;
4. the two candidate steps, parity and then memory. Each reports its own failures before the gate exits non-zero.

The full `scripts/verify.sh` runs M9b after M9. In CI, the `whole-column` job
runs on the self-hosted `[self-hosted, linux, ARM64, chiselkit-heavy]` runners
and the `verify` aggregator requires it. Every earlier gate is unchanged,
including M9's `register`, `verify_round1` broadcast cases and
`durable/whole_column`, all of which a bounded path must still pass.

## Known gaps and notes (not gated)

* **Function lifting over a whole column** also materializes. Examples are `SUM(LEN(A:A))` at 94 MiB on Node and `ISNUMBER(A:A)` inside `SUM(IF(ISNUMBER(A:A),A:A))`. Values are parity-gated. Memory is gated only for the operator, comparison, unary and direct-argument forms above. If a ruling extends it, lifting is a later step.
* **`COUNTIF` over a computed array** (`COUNTIF(A:A*1,0)`) is `#VALUE!` in pristine and the candidate. Excel refuses the formula at entry, because COUNTIF needs a range. It is gated for parity and memory as the brief asks.
* **Pristine divergences from Excel** seen while building the gate, logged and not gated:
  * `XLOOKUP("West",A1:A2&"",B1:B2)` is `#N/A` in pristine and in the fork. Excel returns the match, so XLOOKUP over a computed lookup array is unsupported.
  * `COUNT` over an array is already fixed in the fork by M9.

## Expected candidate failures at lock

These are on main e435ba4, unchanged, on a 4-CPU x86_64 machine. The oracle
and every control pass, and the candidate fails only at the memory step:

| Step | Result at e435ba4 |
| --- | --- |
| parity | 0/81 books (21 fixed + 60 generated, native and WASM): whole-column values already equal pristine |
| memory, session | 9/12 formulas over the twin + 16 MiB. The column forms take 89-269 MiB against a 17 MiB twin; for example, `SUM(A:A*2)` is 126 MiB and `SUM(A:A*B:B)` is 269 MiB. The three `1:1` forms are already within 2 MiB of their twins. |
| memory, hosted | five: 111 MiB against a 2 MiB twin. sales10k: 271 MiB against a 38 MiB twin. |
