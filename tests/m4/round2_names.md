# Round 2: a fixed name that looks relative before installation

At `aeaa2da`, the digest lists a valid workbook name but cannot bind or
patch it. The minimal example is `Driver = (North!$B2)` (the expression
string has parentheses and **no** leading `=`). Set `North!B2` to `23`.
Two formulas `=Driver`, on different sheets and rows, both change from `23`
to `123` when **only** `North!B2` changes to `123`. The pinned IronCalc
`m4-oracle` measures this directly. Yet M4 omits `Driver` from `p`,
rejects `["n","Driver"]`, and rejects `[["n","Driver",0,0,"123"]]`:
`the name 'Driver' is not a single rectangular reference`.

The range case is `Window = (North!B2:D3)`. Upstream `ROWS`/`COLUMNS`
return 2×3. At two separate call sites per corner, `INDEX(Window,…)`
observes `B2,D2,B3,D3` changing from `23,37,51,65` to `123,137,151,165`.
The same coordinates on two other sheets have distinct control values.
M4 rejects the binding and bounded four-member patch. These are lost
schema handles, not evidence that the patch wrote to an unrelated cell.

`Model::new_defined_name` in upstream `base/src/names.rs` calls
`user_formula_to_internal` **before** `parse_defined_names` runs.
`base/src/model.rs` parses and stringifies the input, dropping the redundant
parentheses while retaining whether there was a leading `=`. The resulting
`North!$B2` or `North!B2:D3` passes the single-token reference path in
`base/src/new_empty.rs`; its coordinates are fixed. The M4 `name_area`
helper instead takes the *unmodified schema expression*. It misses that
path on `(` and rejects its fallback parser's relative row or column.
Blindly permitting fallback relative coordinates would be wrong:
`=North!B2` really does read different cells at different caller positions.

Direct reads of `Model.workbook.defined_names[*].formula` from the pinned
upstream crate confirmed the three installed strings: `North!$B2`,
`North!B2:D3`, and `=North!B2`, respectively.

## Controls and limits

| Input | Observed outcome |
|---|---|
| `North!B2:D3`, `= ( North!$B$2:$D$3 ) ` | Fixed. Binding dimensions, explicit journal coordinates, and post-patch observers agree. |
| `'1+Sheet1'!$B$2:$D$3` vs `1+Sheet1!$B$2` | Quoted spelling edits the operator-named tab. Arithmetic reads `12 + 1 = 13`, not its lookalike tab's `79`, and has no writable binding. |
| `'Été d''Ouest'!…`, `東部!$D$3:$B$2` | Spaces, a doubled apostrophe, non-ASCII and reversed corners preserve the target. |
| Sheet `R1C1`, defined name `R1C1_driver` | A1 expression on that tab works; exact defined name `R1C1` and R1C1-coordinate expression `R1C1!R2C2:R3C3` fail upstream schema installation. |
| Sheet `Maße`, `MASSE!…` | Lone-token uppercase sheet lookup finds the right tab. `(MASSE!$B$2)` fails upstream installation. `Maße` and `Masse` cannot coexist as sheet titles in either implementation. No first-match collision. |
| `'[Other.xlsx]North'!$B$2`, `[Other.xlsx]North!$B$2` | Upstream rejects the schema, as does the candidate. No local replacement target is expected. |
| `North!$2:$3`, `North!$B:$D` | Fixed, respectively 2×16,384 and 1,048,576×3. Only bounded low-offset members are read/written. One-past-end offsets reject; neither the test nor its observers expand the grid. |
| `=North!B2` | Live upstream observers at `Sheet1!J9` and `Proof!J13` see different values, `32` and `48`. Candidate correctly refuses a static binding. |

Name-key case folding is separate from sheet lookup: with a defined name
`Maße`, upstream cell formulas `=Maße` and `=maße` read the named value;
`=MASSE` does not. The existing M4 facade contract/test deliberately accepts
`["n","MASSE"]` and returns canonical `Maße`. This is **not** graded as an
M4 failure. External files, runtime name creation, reference-returning
functions and alias chains are not requirements of this test.

## Reproduce

```sh
export CARGO_TARGET_DIR="$PWD/target"
cargo build --manifest-path crates/diff-harness/m4/oracle/Cargo.toml
cargo test --manifest-path crates/diff-harness/m4/candidate/Cargo.toml --test round2_names
```

Debug run on `aeaa2da`: **4 passed, 2 failed** (scalar and range above).
The test launches the independently built, same-profile `m4-oracle`
executable before checking the candidate, not a second copy of the M4 parser.
