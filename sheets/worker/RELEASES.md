# Engine releases

One section per engine release id (`engine` in `dist/contract.json`:
`chiselkit-sheet-` and the `engine-core` version), newest first. `Values`
compares a release's values with the release before it.

## chiselkit-sheet-0.2.0

Values: unchanged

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
  this build only opened are unaffected. Journal rows do not change, and
  whatever the earlier build records is marked version 1, so rolling forward
  again replays and verifies every row.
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
