# M3: `verify_integrity()` flags

Report the **current workbook**, across every tab and independent of trace
targets. The audit does not edit, recalculate, increment `tx_id`, or inspect
formatted display strings. Run it on a committed batch postimage. Keep the M2
atomic boundary: intermediate writes within one batch are not prior states.

The wire result is the `flags` array. Each object has exactly `kind` and
`cells`, e.g. `{"kind":"CircularReference","cells":[[1,3,2],[93,1,1]]}`.
Use stable sheet IDs and one-based row/column. Sort cells numerically by
`(sheet_id,row,col)`. Deduplicate identical flags and sort the array by
`(kind,cells)` ascending, comparing the kind strings lexically and the address
lists lexicographically. There is no severity, message, or count field. A cell
may legitimately participate in different kinds. Empty result: `[]`.

## FormulaOverrideDetected — one flag per literal

A literal is a **nonempty authored input not stored as a formula**. Use
IronCalc's stored formula identity: `-A9` can be a formula while `-5` is a
number. A non-null M2 hash identifies a stored formula, but a null hash
does not identify a literal. A cleared address and an unauthored spill output are not literals.
A literal's type and its equality to the old result do not excuse an override.

Flag a literal if either of the following witnesses exists:

1. **Committed history:** a set at that address previously changed its
   committed stored formula to a literal, and the address has stayed a literal
   since. An intervening clear or formula ends this witness. This handles
   first/last members, multiple adjacent overrides, and even an isolated
   one-cell template; its own preimage establishes intent without guessing
   from a neighboring input. Compare each batch's preimage and postimage only.
   Loading or replaying the same journal must give the same witnesses.
2. **Current structure:** its two immediate neighbors above and below, or
   its two immediate neighbors to the left and right **on the same tab**, are
   both stored formulas with the same copy-relative AST template. It takes
   just one such axis. There is no search through gaps. Never extrapolate
   a pattern outward from one neighbor or treat every column containing a
   formula as a formula column.

For template equality, preserve AST operators and operand order, call names
and arity, named references, typed constants, and optional explicit sheet
qualifiers. Ignore grouping parentheses, insignificant whitespace and the
case of identifiers/sheet names. Compare decoded string constants exactly;
`"A4"` in a string is not a reference. For each A1 reference, encode each
axis as either `absolute(index)` if it carries `$`, or `relative(index -
formula_position)` otherwise. Normalize the two range endpoints the same
way as any other reference. Do not simplify algebra, expand names, substitute
dynamic values, or equate qualified and unqualified references.

For example, `=A4*2`, `10`, `=A6*2` in B4:B6 flags B5 even without a
journal preimage. `=A4*2`, `10`, `=A4*2` does **not**: the templates have
different row offsets. A legal input between incompatible formulas, a blank
between compatible formulas, or a literal immediately beyond a formula run
with no formula preimage is not evidence. This policy detects a shape, not a
person's motive; an intentional literal in exactly the same interior shape is
indistinguishable without an external schema.

## OrphanNumericRow — the omitted numeric cells on one row

Use the [static graph and SUM-area ruling](m3.md#static-integrity-ruling--david-2026-12-11-go-static).
Normalize each statically known direct argument area of every `SUM` to
inclusive `(top,left)..(bottom,right)` on its own tab. This includes SUMs
inside unused branches, not just calls that ran. A scalar expression such
as `SUM(A1*B1)` mentions A1 and B1 but does not establish a sum rectangle.

Test row `top - 1` and row `bottom + 1`, if in bounds. On each, collect only
authored **numeric literals** between `left` and `right` inclusive. No
numeric-looking text, blanks, computed totals, spill children, numbers in
other columns, or second-away rows. If the set is nonempty and **none** of
those numeric cells has an inbound static mention from **any** formula on any
sheet, flag the collected cells together. An independently referenced number
in that span means it is not an unreferenced row in that span; do not emit a
partial-row flag for the remaining numbers. Evaluate the rule per rectangle,
not per `SUM` occurrence: duplicate witnesses of the same group produce just
one flag. This is adjacency to a sum, not a screen for every unused number.

## CircularReference — one flag per cyclic component

Compute strongly connected components of the current directed static
graph. Emit exactly one flag with **all and only** the vertices of each
nontrivial SCC, or the single vertex of a singleton with a self-edge. Use
all branches and stable sheet IDs; do not add runtime destinations or spill-ownership edges;
do not classify a leaf, feeder or downstream caller as cyclic just because
it reaches a cycle. A formula edit or deleted edge can split or remove
an SCC on the next transaction. **Never use `#CIRC!` (or any other result
value) as a membership test.** An acyclic `=#CIRC!` and its dependent both
carry that error without forming a cycle.

## Acceptance campaign

The harness first obtains the complete untouched-oracle snapshots. A Python
referee resolves static mentions from syntax and schema, independently of
the active-read referee, and computes copy signatures, history, omitted rows and SCCs outside
the engine. The gate checks hand-labeled small histories as a control on the
referee before comparing the candidate. These cover mixed-pattern negatives,
numerical and text literals, both copy axes, the grid's first and last rows,
grouped/mutually referenced numeric candidates, restorations, a cross-tab
runtime-only cycle (not reported) and an independent static self-loop.

Every one of the ten locked fixtures must have **zero clean flags**. For each,
replace native vertical and horizontal model formulas with literals copied
from their oracle numbers, add an omitted numeric entry just past the
records sum, and inject a two-member cycle. Verify on the oracle **after**
the edit that each targeted overwrite is a literal and all 64 value bits
are unchanged. Both the independent referee and the candidate must report
the exact labeled groups (100% targeted detection **and no extras**).

### Re-ruling of earlier gate labels (2026-12-11)

| Class | Independent static expectation and reason |
|---|---|
| Locked fixtures | Still `[]` for each clean book. Each simple injection still produces two overrides, one omitted row and one two-cell SCC: their witnesses are literal replacements, an explicit sum range, and direct references. |
| Original 4,110-fault campaign | Per book, the same seeded writes now plant **319** static faults at injection: 208 overrides, 31 orphan groups, 80 SCCs. Of the old 83 orphan groups, 52 abut only computed OFFSET/INDIRECT targets, not authored SUM areas. The old 40 singleton loops through address strings have no textual self-link. These are now checked **negatives**, not discarded tests. |
| Static positive replacements | On disjoint columns retain each generated group's rows and shape with an explicit rectangle (52 groups/book); plant 40 syntactic self-links in untaken IF arms. The augmented campaign must still detect **411 per book, 4,110 total**: 208 overrides, 83 orphan groups and 120 SCCs. |
| Merges, splits and repairs | Every original seeded scenario goes through `0/0/319/265/319/0/0` flags. The augmented run goes through `0/0/411/331/411/0/0`. At merge, 40 pairs of cross-tab SCCs merge, while new explicit readers veto 40 row groups in the augmented book. Splitting restores the original groups. Counts alone do not pass: check the full ordered membership of every flag in every state, including repairs and initially clean variants. |
| Rounds 1–2 selectors | Dormant, error, volatile and out-of-range selectors cannot prune an arm. A textual self-link stays an ordinary singleton on either branch. CHOOSE alternatives supply every concrete SUM rectangle; a computed OFFSET supplies none, even when its base has a static self-link. Direct SUMs inside the selector still count. |
| Round 3 unsettled traces and metadata | Possible trace edges cannot create or suppress a static SCC. A volatile IF back-edge is static; a back-edge through only a computed dynamic destination is not. An ISFORMULA guard or SUBTOTAL identity change can switch a trace, not the report: only removing the last mention restores the orphan. |
| Templates, journal identity, proofs and timing | Unchanged: the revised relation determines only orphan and cycle flags. The oracle still supplies typed values and parse/identity facts, never expected graph edges. Every existing exact/qualified trace, clean negative, schedule, isolation and p99 check still runs. |
