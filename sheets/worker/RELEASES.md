# Engine releases

One section per engine release id (`engine` in `dist/contract.json`:
`chiselkit-sheet-` and the `engine-core` version), newest first. `Values`
compares a release's values with the release before it.

## chiselkit-sheet-0.2.0

Values: changed only where two dynamic arrays meet in a live session, in what undo and revertTo restore to an imported cell, and in .xlsx cells that declare a number but hold none (below)

- DAV-25 decision B, the value digest kept per block of 64 rows (digest
  version 2): every digest this build records is version 2, so a write
  rehashes only the blocks it changed. Values are unchanged; only the digest
  string is. For an existing workbook `head.digest` changes once, at the
  first committed write after the upgrade (`apply`, `importCsv` or
  `revertTo`), from the version 1 string of the old state to the version 2
  string of the new one. Opening it does not change it: a cold open checks
  the recorded digest in the version it was recorded in (`identity`,
  `snapshots` and `digests` carry `digest_version`; a row from before it is
  version 1). `digest({at})` keeps answering the string recorded at that
  transaction, so a history holds version 1 strings before the upgrade and
  version 2 after it, and a transaction from before M12, which recorded no
  digest, is answered in version 1. Digests compare only within one version:
  a `revertTo` across the upgrade answers the version 2 digest of the old
  state, not the version 1 string recorded for it.
- Rollback from the version 2 digest: an earlier build of this release
  cannot reproduce a version 2 digest. A workbook this build wrote to answers
  `EngineMismatch` (retryable) on a cold open there, unless `HOST` carries
  `"migrate": ["engine"]`, which records the head's digest again in version 1;
  its snapshots are ignored and the journal replays from the base. Workbooks
  this build only opened are unaffected. Journal rows do not change, and the
  head (`identity`) and every snapshot the earlier build records are marked
  version 1, so rolling forward again replays and verifies every row. One
  label is left wrong: that migration rewrites the head's `digests` row with
  its version 1 string but keeps the row's `digest_version` at 2, a column
  the earlier build does not know. Only `identity` and `snapshots` say which
  version a digest is checked in; read a `digests` row's string, not its
  label.
- DAV-25 decision A (chiselkit-sheet#20): when two dynamic arrays spill
  into a cell that neither held before, the formula first in sheet order
  (sheet, then row, then column) now wins in a live session too, as it
  already did whenever the workbook was reopened; the other answers
  `#SPILL!`. Example: A1 = 2, A3 = `=SEQUENCE(1,A1)`, C1 = `=SEQUENCE(A1)`,
  then A1 = 3. C1 now spills 1, 2, 3 down and A3 is `#SPILL!`; before, a
  live session showed the reverse and the workbook then answered
  `EngineMismatch` on every cold open. An array that already holds cells
  keeps them, as before. A workbook that met such a collision before the
  upgrade recorded the old live winner, so it still answers `EngineMismatch`
  until `HOST` carries `"migrate": ["engine"]`.
- A formula whose spill shrinks while, in the same write, another array
  spills into the cells it left gets its right value again
  (chiselkit-sheet#30, CHIS-201). A1 = 1 and B2 =
  `=IF(A1=1,SEQUENCE(2,2),IF(AND(C2="",C3=""),IF(ISERROR(C1),5,6),7))`,
  then A1 = 0 and C1 = `=SEQUENCE(3)` in one write: B2 is 7 and C1 spills
  1, 2, 3, live and on every cold open, as the M12 build shows them live
  and when it reopens the workbook. The builds between DAV-25 decision A and
  chiselkit-sheet#30, which were not deployed, showed `#CIRC!` in B2 and C1;
  a workbook one of them wrote answers `EngineMismatch` here until `HOST`
  carries `"migrate": ["engine"]`, which records 7 and 1, 2, 3. Rolling a
  workbook this build wrote back to an earlier build with
  `"migrate": ["engine"]` records what that build's replay gives, `#CIRC!`
  in B2 and C1; rolling forward again then answers `EngineMismatch` until
  `HOST` carries `"migrate": ["engine"]` again.
- A cell of an .xlsx that declares a number but holds no value
  (`<c t="n"/>`, `<v/>` or `<v></v>`, as some writers save a formatted empty
  cell) is imported as a blank that keeps its format, not as the number 0
  (chiselkit-sheet#30). `COUNT`, `COUNTA` and `ISBLANK` now see it as empty,
  and so do the functions that skip empty cells, such as `AVERAGE`; `SUM`
  gives what it gave. A workbook opened from such a file before the
  upgrade recorded the zeros. While it has no snapshot (one is written
  every 64 journal rows), a cold open
  imports the file again and answers `EngineMismatch` (retryable) until
  `HOST` carries `"migrate": ["engine"]`, which records the blanks. A
  workbook with a snapshot opens from it and keeps its zeros, until a cold
  open that cannot use the snapshot replays from the file and answers
  `EngineMismatch` in the same way.
- RAND, RANDARRAY and RANDBETWEEN draw what they drew before. Hosted
  sessions key every draw by cell, and a formula run again after a restart
  starts its draws again (M5), so the restarts decision A adds do not move
  them. The draw-position difference registered with decision A
  (docs/contracts/m13.md §4.1) is M2's only: M2's referee and its candidate
  both draw from one unkeyed stream, which no hosted build uses.
- The engine is built at opt-level 2 instead of z (chiselkit-sheet#21,
  DAV-25 decision C): faster, and about 1.04 MB brotli instead of 0.79 MB.
  Every value, reply and digest of the M13 histories is identical to the
  build at z.
- Undo and `revertTo` restore an imported cell's exact value
  (chiselkit-sheet#15): `previous`, and the inputs `revertTo` writes, now
  quote text that would otherwise read as another type and write numbers in
  full. Text "00123" from an .xlsx is restored as `'00123` (it came back as
  the number 123), text "TRUE" as `'TRUE` (it came back as the logical TRUE), and a date
  stored as 46082.75 as `46082.75` (it came back as its display, 2026-03-01,
  losing the time). Journal rows written before keep the inputs they
  recorded.
- A reference left as `#REF!` keeps the name of its tab (chiselkit-sheet#15):
  after a deleteColumns turned `'Q Sales 1'!F18` into `'Q Sales 1'!#REF!`,
  renaming the tab to "Plan 2" now rewrites it to `'Plan 2'!#REF!` in cell
  formulas and in defined names (workbook and sheet scoped), and deleting the
  tab rewrites it to `#REF!`. Before, the old tab name stayed in `read`
  formulas, `inspect` names and `changes.names`. Values are `#REF!` either
  way.
- M12 (production polish): `fork`, `stats`, `digest` at a past transaction,
  `diffLimit`, `importCsv`, import and workbook limits (`ImportTooLarge`,
  `WorkbookTooLarge`) and a time zone per workbook. Every workbook is `UTC`
  unless it sets a zone, so existing workbooks keep their values.
- M12 cold open: snapshots carry the workbook's values, and a cold open
  replays the rows after the newest snapshot without evaluating, then
  evaluates once; a result that does not reproduce the recorded digest falls
  back to the full replay.
- M11: structure, tabs, names, number formats and display, change data,
  undo, `revertTo`, `changesSince` and the agent reads.
- M10: the hosted `Sheets` Worker, one SQLite Durable Object per workbook.

Journal compatibility is forward only. A release replays every row an
earlier release wrote, but not rows from a later one: M10 cannot replay
M11's version 2 rows (structural and ordered entries) and neither M10 nor
M11 can replay M12's version 3 rows (`importCsv`, whose file is stored
beside the row), a load in a time zone other than UTC, or the base of a
workbook made by `fork`. Snapshots written by M12 carry the workbook as
.xlsx, which M10 cannot restore (M10 then replays from the base). Rolling
back past M12 is therefore safe only for workbooks that were not forked and
never used `importCsv`, `setTimeZone` or a `timeZone` at load; roll forward
instead.
