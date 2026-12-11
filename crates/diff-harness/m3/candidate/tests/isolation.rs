use engine_core::{Edit, Workbook};
use engine_store::SqliteStore;
use serde_json::{json, Value};
use std::path::Path;

fn add(sheet_id: u32, name: &str) -> Edit {
    Edit::AddSheet {
        sheet_id,
        name: name.into(),
    }
}

fn set(sheet_id: u32, row: i32, col: i32, input: &str) -> Edit {
    Edit::Set {
        sheet_id,
        row,
        col,
        input: input.into(),
    }
}

fn snapshot(book: &Workbook) -> Value {
    let catalog = book.sheet_catalog();
    let mut addresses = book.cell_addresses();
    addresses.sort();
    let cells: Vec<_> = addresses
        .into_iter()
        .map(|(id, row, col)| {
            let index = catalog.iter().position(|(i, _)| *i == id).unwrap() as u32;
            json!([
                id,
                row,
                col,
                book.cell_input(id, row, col).unwrap(),
                book.cell_value(index, row, col).unwrap()
            ])
        })
        .collect();
    json!([catalog, cells])
}

fn ask(book: &Workbook) -> Value {
    let exact = book.trace_cell((1, 1, 3)).unwrap();
    let possible = book.trace_cell_possible((1, 1, 4)).unwrap();
    let flags = book.verify_integrity().unwrap();
    json!([exact, possible, flags])
}

#[test]
fn queries_are_invisible_to_commits_and_sqlite_replay() {
    let history = [
        vec![
            add(42, "probe 2"),
            set(42, 1, 1, "15"),
            set(1, 1, 1, "1"),
            set(1, 1, 2, "=SEQUENCE(2)"),
            set(1, 1, 3, "=IF(A1,INDIRECT(\"'probe 2'!A1\"),B2)"),
            set(1, 1, 4, "=IF(RAND()<0.5,B2,A1)"),
            set(1, 1, 5, "=NOW()"),
        ],
        vec![add(43, "probe 43"), set(43, 1, 1, "19"), set(1, 1, 1, "0")],
        vec![
            set(1, 1, 3, "=IF(A1,B2,INDIRECT(\"'probe 43'!A1\"))"),
            set(1, 1, 2, "17"),
        ],
    ];
    let mut warm = Workbook::new().unwrap();
    let mut cold = Workbook::new().unwrap();
    let mut store = SqliteStore::open(Path::new(":memory:")).unwrap();
    let mut expected = Vec::new();
    for (i, ops) in history.into_iter().enumerate() {
        let clock = 1_700_000_000_000 + 1000 * i as i64;
        let seed = 19 + i as u64;
        let (diff, delta) = warm.apply_batch(ops.clone(), clock, seed).unwrap();
        let (control, plain_delta) = cold.apply_batch(ops.clone(), clock, seed).unwrap();
        let bytes = serde_json::to_vec(&diff).unwrap();
        assert_eq!(bytes, serde_json::to_vec(&control).unwrap());
        assert_eq!(delta, plain_delta);
        assert_eq!(delta.ops, ops);
        store.append(&delta).unwrap();
        let state = snapshot(&cold);
        assert_eq!(snapshot(&warm), state);
        let proof = ask(&warm);
        assert_eq!(snapshot(&warm), state);
        assert!(warm
            .apply_batch(vec![set(1, 1, 1, "9"), add(250, "[probe 2]")], clock, seed)
            .is_err());
        assert_eq!(ask(&warm), proof);
        assert_eq!(snapshot(&warm), state);
        expected.push((delta, bytes, state, proof));
    }
    let mut replay = Workbook::new().unwrap();
    let rows = store.load().unwrap();
    assert_eq!(rows.len(), expected.len());
    for (row, (want, bytes, state, proof)) in rows.into_iter().zip(expected) {
        assert_eq!(row, want);
        let (diff, _) = replay.apply_batch(row.ops, row.clock_ms, row.seed).unwrap();
        assert_eq!(serde_json::to_vec(&diff).unwrap(), bytes);
        assert_eq!(ask(&replay), proof);
        assert_eq!(snapshot(&replay), state);
    }
}
