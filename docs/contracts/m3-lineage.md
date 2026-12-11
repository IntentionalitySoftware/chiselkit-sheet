# M3 lineage: what `trace_cell` proves

A proof describes the **current committed workbook**, not an evaluation log.
It answers “which values supply this result now?” Two equal numeric results
can have different proofs after a selector changes. Stable sheet IDs are not
tab indices. The gate takes formula identity, typed values and current spill
ownership from a freshly evaluated, same-profile **upstream** model; no engine
edge list or evaluator callback is used.

## Canonical proof

`Addr` is `[sheet_id,row,col]`, rows and columns are one-based. For example,
after committing `A1=2` and the raw input `+A1` in B1 in transaction 1:

```json
{"target":[1,1,2],"nodes":[
  {"cell":[1,1,1],"value":["number","4000000000000000"],"formula":null,"reads":[],"last_tx":1},
  {"cell":[1,1,2],"value":["number","4000000000000000"],"formula":"+A1","reads":[[1,1,1]],"last_tx":null}
]}
```

- Return exactly one proof per requested target, in request order (also for
  literal or blank targets). Include the target and exactly its transitive
  closure, once per address, using current **direct** `reads` as edges.
  Diamonds share nodes. For a cycle, retain its back edge but do not expand
  an address twice.
- `nodes` and each `reads` list sort ascending by the **numeric** triple,
  independent of sheet name, tab order, traversal or input order. `reads`
  has no duplicates. JSON object member order and whitespace are immaterial;
  all fields, array ordering and M2 tagged value payloads are exact.
- A stored formula's `formula` is the verbatim last authored raw string,
  not a reconstructed formula and not normalized. Use IronCalc's stored
  formula identity (including signed formulas), not an `=` prefix test.
  Its `last_tx` is null even when it has no inputs. M2's hash is not a
  formula identity predicate.
- An unauthored, current **spill child** has `formula:null`, one direct read
  (the anchor), and `last_tx:null`. It is a derived node, not a journal leaf.
  If the array shrinks or is blocked, stale child-to-anchor edges disappear.
- Every other nonformula cell is a leaf: `formula:null`, `reads:[]`.
  `last_tx` is the ID of the latest successful batch that **set this address**,
  including same-input writes, clears of already blank cells, and multiple
  writes that restore the original input. If it was never set, use null.
  A vacated spill child follows this same rule; materialization of an array
  element is not a journal write.
- All values, even cycle intermediates and cleared leaves, use M2's exact
  tags. A blank never becomes numeric zero, `""`, or SQL/JSON null.

## Resolving direct reads

Treat a reference as a coordinate until something consumes its value. Expand
a consumed rectangle to **every coordinate**, including blanks, in its active
extent, not just materialized cells, corners or changed inputs. A workbook
name resolves to its declared absolute sheet-qualified A1 cell or range;
the name itself is not a proof node.

| Construct | Reads |
|---|---|
| `+A1`, `=A1+B1`, `=SUM(A1:A3)` | Referenced operands (inclusive cells for a rectangle). Eager scalar operators and aggregate arguments contribute their union. |
| `=IF(test,yes,no)` | Values supplying the scalar predicate and **only the selected arm**; an error predicate selects neither. |
| `=INDIRECT(expr)` | Inputs building the A1 text plus the cell(s) to which that text currently resolves; invalid A1 text has no resolved target. A quoted string resembling a cell address isn't a read on its own. |
| `=SUM(OFFSET(base,rows,cols,height,width))` | Inputs supplying offsets/dimensions and every cell in the resulting rectangle. The base contributes coordinates only: **do not** read its value unless the result includes it. Without explicit dimensions inherit the base's shape. |
| `=SUM(B2:OFFSET(B1,Sheet1!A1,1))` | Endpoint selectors (`Sheet1!A1`) and the inclusive selected rectangle, not just its endpoints. |
| spilled child of `=SEQUENCE(A1)` | Child reads anchor; anchor reads A1. A reader of the child names the child, not a shortcut to A1. |

Use the current committed selector values, including formula-produced text,
booleans and numeric values. The selector cell is a direct read: do not
inline its own dependencies into a different formula's `reads`. A proof
containing the selector traverses its own formula in turn.

## Executable referee scope

The gate is a scoped **dependency** interpreter. It does not reimplement
IronCalc values. Its authored grammar is A1 with optional sheet and `$`
anchors, quoted names (doubled apostrophes), absolute workbook names, forward
finite rectangular ranges, parentheses, unary signs, arithmetic including
`^`, comparisons, `&`, literals, scalar `IF`, `SUM`/`MIN`/`MAX`/`ROUND`/`ABS`/
`AVERAGE`, A1 `INDIRECT`, `OFFSET` and `SEQUENCE`. Floating values and errors
in proof nodes are always copied from upstream, not calculated in Python.
For reference resolution the suite uses finite numeric offsets, positive
dimensions, scalar numeric/boolean predicates and integer/text concatenation.
Expression-built rectangles use ordered bounds on one sheet; a bare second
A1 in `Sheet!A1:B3` inherits the first cell's sheet. Whole-column ranges,
R1C1 text, 3D ranges, other implicit reads, array predicates and unlisted
functions are not claimed as differential coverage.

`tests/m3/lineage.py` supplies `proofs(scenario,snapshots)` for active-read
explanations. Integrity uses a [separate static relation](m3-integrity.md);
its flags are not obtained by traversing these proofs. `lineage_cases()` includes
equal-value retargeting, sparse blanks, coalesced journal writes, verbatim
signed formulas, three stable sheet IDs in nonnumeric tab order, a diamond,
an active-branch cycle and its recovery, and spill ownership transitions.
The oracle's `spills` list contains `[child_addr,anchor_addr]` pairs from
the stored upstream `SpillCell`, not a guessed rectangle. Oracle control
values exercise the formulas before any candidate comparison.
