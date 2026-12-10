PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE tx(
    tx_id INTEGER PRIMARY KEY,
    clock_ms INTEGER NOT NULL,
    seed INTEGER NOT NULL
) STRICT;
CREATE TABLE op(
    tx_id INTEGER NOT NULL REFERENCES tx(tx_id),
    seq INTEGER NOT NULL,
    kind INTEGER NOT NULL,
    sheet_id INTEGER NOT NULL,
    row_no INTEGER,
    col_no INTEGER,
    text TEXT NOT NULL,
    PRIMARY KEY(tx_id,seq)
) WITHOUT ROWID, STRICT;
