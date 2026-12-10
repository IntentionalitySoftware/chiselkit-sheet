//! Native reference store for the M2 journal: every committed batch is one
//! SQLite transaction in the shared two-table schema (`tx`, `op`). Only the
//! submitted inputs are stored; a workbook is rebuilt by replaying them.
//! Native only: nothing here is built for `wasm32`.
#![cfg(not(target_arch = "wasm32"))]

use std::path::Path;

use engine_core::{Edit, RowDelta};
use rusqlite::{params, Connection, TransactionBehavior};

/// The shared wire schema, verbatim (`tests/m2/store/schema.sql`).
const SCHEMA: &str = "\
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
";

const SET: i64 = 0;
const ADD_SHEET: i64 = 1;

/// A journal of committed batches in one SQLite database file.
pub struct SqliteStore {
    db: Connection,
}

impl SqliteStore {
    /// Opens the database at `path`, creating the schema in an empty one.
    pub fn open(path: &Path) -> Result<Self, rusqlite::Error> {
        let db = Connection::open(path)?;
        db.pragma_update(None, "journal_mode", "WAL")?;
        db.pragma_update(None, "foreign_keys", "ON")?;
        let tables: i64 = db.query_row("SELECT count(*) FROM sqlite_schema", [], |r| r.get(0))?;
        if tables == 0 {
            let tx = db.unchecked_transaction()?;
            tx.execute_batch(SCHEMA)?;
            tx.commit()?;
        }
        Ok(Self { db })
    }

    /// Journals one committed batch in a single transaction.
    pub fn append(&mut self, delta: &RowDelta) -> Result<(), rusqlite::Error> {
        let seed = i64::try_from(delta.seed)
            .map_err(|e| rusqlite::Error::ToSqlConversionFailure(Box::new(e)))?;
        let tx_id = i64::try_from(delta.tx_id)
            .map_err(|e| rusqlite::Error::ToSqlConversionFailure(Box::new(e)))?;
        let tx = self
            .db
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        tx.execute(
            "INSERT INTO tx(tx_id, clock_ms, seed) VALUES (?1, ?2, ?3)",
            params![tx_id, delta.clock_ms, seed],
        )?;
        {
            let mut insert = tx.prepare(
                "INSERT INTO op(tx_id, seq, kind, sheet_id, row_no, col_no, text) \
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            )?;
            for (seq, op) in delta.ops.iter().enumerate() {
                match op {
                    Edit::Set {
                        sheet_id,
                        row,
                        col,
                        input,
                    } => insert
                        .execute(params![tx_id, seq as i64, SET, sheet_id, row, col, input])?,
                    Edit::AddSheet { sheet_id, name } => insert.execute(params![
                        tx_id,
                        seq as i64,
                        ADD_SHEET,
                        sheet_id,
                        None::<i64>,
                        None::<i64>,
                        name
                    ])?,
                };
            }
        }
        tx.commit()
    }

    /// Every journaled batch, in transaction and sequence order.
    pub fn load(&self) -> Result<Vec<RowDelta>, rusqlite::Error> {
        let mut deltas: Vec<RowDelta> = Vec::new();
        let mut txs = self
            .db
            .prepare("SELECT tx_id, clock_ms, seed FROM tx ORDER BY tx_id")?;
        let rows = txs.query_map([], |r| {
            Ok(RowDelta {
                tx_id: r.get::<_, i64>(0)? as u64,
                clock_ms: r.get(1)?,
                seed: r.get::<_, i64>(2)? as u64,
                ops: Vec::new(),
            })
        })?;
        for row in rows {
            deltas.push(row?);
        }
        let mut ops = self.db.prepare(
            "SELECT tx_id, kind, sheet_id, row_no, col_no, text FROM op ORDER BY tx_id, seq",
        )?;
        let mut rows = ops.query([])?;
        let mut cursor = 0usize;
        while let Some(r) = rows.next()? {
            let tx_id = r.get::<_, i64>(0)? as u64;
            let kind: i64 = r.get(1)?;
            let sheet_id: u32 = r.get(2)?;
            let text: String = r.get(5)?;
            let op = match kind {
                SET => Edit::Set {
                    sheet_id,
                    row: r.get(3)?,
                    col: r.get(4)?,
                    input: text,
                },
                ADD_SHEET => Edit::AddSheet {
                    sheet_id,
                    name: text,
                },
                other => {
                    return Err(rusqlite::Error::IntegralValueOutOfRange(1, other));
                }
            };
            while cursor < deltas.len() && deltas[cursor].tx_id != tx_id {
                cursor += 1;
            }
            let delta = deltas
                .get_mut(cursor)
                .ok_or(rusqlite::Error::QueryReturnedNoRows)?;
            delta.ops.push(op);
        }
        Ok(deltas)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("journal.db");
        let deltas = vec![
            RowDelta {
                tx_id: 1,
                clock_ms: -5,
                seed: i64::MAX as u64,
                ops: vec![
                    Edit::Set {
                        sheet_id: 1,
                        row: 1,
                        col: 1,
                        input: "=A2".into(),
                    },
                    Edit::AddSheet {
                        sheet_id: 9,
                        name: "Données".into(),
                    },
                    Edit::Set {
                        sheet_id: 1,
                        row: 1,
                        col: 1,
                        input: String::new(),
                    },
                ],
            },
            RowDelta {
                tx_id: 2,
                clock_ms: 0,
                seed: 0,
                ops: vec![],
            },
        ];
        {
            let mut store = SqliteStore::open(&path).unwrap();
            for d in &deltas {
                store.append(d).unwrap();
            }
        }
        let store = SqliteStore::open(&path).unwrap();
        assert_eq!(store.load().unwrap(), deltas);
    }
}
