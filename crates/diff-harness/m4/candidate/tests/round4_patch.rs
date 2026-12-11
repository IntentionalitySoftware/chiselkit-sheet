use base64::{engine::general_purpose::STANDARD, Engine};
use engine_core::{CellValue, Edit, RowDelta, Workbook};
use engine_store::SqliteStore;
use serde_json::{json, Value};

const NORTH: u32 = 73;
const SOUTH: u32 = 9;
const EMPTY_HASH: &str = "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=";

fn schema() -> Workbook {
    Workbook::with_schema(
        &[(1, "Sheet1".into()), (NORTH, "North".into())],
        &[("Adjustments".into(), "North!$D$10:$E$11".into())],
    )
    .unwrap()
}

fn set(sheet_id: u32, row: i32, col: i32, input: &str) -> Edit {
    Edit::Set {
        sheet_id,
        row,
        col,
        input: input.into(),
    }
}

fn initial_book() -> (Workbook, RowDelta) {
    let mut book = schema();
    let (_, load) = book
        .apply_batch(
            vec![
                set(NORTH, 4, 1, "Units"),
                set(NORTH, 4, 2, "5"),
                set(NORTH, 7, 1, "Net"),
                set(NORTH, 7, 2, "=B4+SUM(Adjustments)"),
                set(NORTH, 10, 4, "1"),
                set(NORTH, 10, 5, "2"),
                set(NORTH, 11, 4, "3"),
                set(NORTH, 11, 5, "4"),
            ],
            1000,
            11,
        )
        .unwrap();
    (book, load)
}

fn parse(wire: &str) -> Value {
    serde_json::from_str(wire).unwrap()
}

fn kpi(catalogue: &Value, sheet_id: u32) -> usize {
    catalogue["k"]
        .as_array()
        .unwrap()
        .iter()
        .position(|k| k == &json!(["Net", sheet_id, 7, 2]))
        .unwrap()
}

fn expected_diff(tx: u64, mut pairs: Vec<(usize, f64, f64)>) -> Value {
    pairs.sort_by_key(|p| p.0);
    let indices: Vec<_> = pairs.iter().map(|p| p.0).collect();
    let bytes: Vec<_> = pairs
        .iter()
        .flat_map(|&(_, a, b)| [a, b])
        .flat_map(f64::to_be_bytes)
        .collect();
    json!({"tx":tx,"k":[indices,STANDARD.encode(bytes)],"other":[0,EMPTY_HASH]})
}

#[test]
fn failed_refresh_keeps_old_scope_until_appended_sheet_is_described() {
    let (mut book, _) = initial_book();
    let old = parse(&book.describe_model(1500).unwrap());
    book.apply_batch(
        vec![
            Edit::AddSheet {
                sheet_id: SOUTH,
                name: "South".into(),
            },
            set(SOUTH, 4, 1, "Units"),
            set(SOUTH, 4, 2, "20"),
            set(SOUTH, 7, 1, "Net"),
            set(SOUTH, 7, 2, "=B4*3"),
        ],
        2000,
        22,
    )
    .unwrap();
    let error = parse(&book.describe_model(1).unwrap_err());
    assert_eq!(error["code"], "BudgetExceeded");
    assert_eq!(error["budget"], 1);
    assert!(error["required"].as_u64().unwrap() > 1);

    let mixed = json!([["p", "North", "Units", "99"], ["p", "South", "Units", "11"]]);
    assert!(book
        .apply_semantic_patch_journaled(&mixed.to_string(), 3000, 33)
        .is_err());
    assert_eq!(book.cell_input(NORTH, 4, 2).unwrap().as_deref(), Some("5"));
    assert_eq!(book.cell_input(SOUTH, 4, 2).unwrap().as_deref(), Some("20"));
    let retained = json!([
        ["p", "North", "Units", "6"],
        ["n", "Adjustments", 0, 0, "2"]
    ]);
    let wire = book
        .apply_semantic_patch(&retained.to_string(), 3000, 33)
        .unwrap();
    assert_eq!(
        parse(&wire),
        expected_diff(3, vec![(kpi(&old, NORTH), 15., 17.)])
    );

    let new = parse(&book.describe_model(1500).unwrap());
    let mixed = json!([["p", "South", "Units", "11"], ["p", "North", "Units", "5"]]);
    let (wire, row) = book
        .apply_semantic_patch_journaled(&mixed.to_string(), 4000, 44)
        .unwrap();
    assert_eq!(row.ops, vec![set(SOUTH, 4, 2, "11"), set(NORTH, 4, 2, "5")]);
    assert_eq!(
        parse(&wire),
        expected_diff(
            4,
            vec![(kpi(&new, SOUTH), 60., 33.), (kpi(&new, NORTH), 17., 16.)]
        )
    );
}

#[test]
fn mixed_patch_replays_verbatim_ordered_edits_then_resumes_after_describe() {
    let (mut live, load) = initial_book();
    let digest = parse(&live.describe_model(1500).unwrap());
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("round4.sqlite");
    let mut store = SqliteStore::open(&path).unwrap();
    store.append(&load).unwrap();
    let invalid = json!([
        ["n", "Adjustments", 0, 0, ""],
        ["n", "Adjustments", 1, 2, "8"]
    ]);
    assert!(live
        .apply_semantic_patch_journaled(&invalid.to_string(), 2000, 22)
        .is_err());
    assert_eq!(live.cell_input(NORTH, 10, 4).unwrap().as_deref(), Some("1"));
    assert_eq!(live.cell_value(1, 7, 2).unwrap(), CellValue::Number(15.));

    let ops = json!([
        ["p", "North", "Units", "6"],
        ["n", "Adjustments", 0, 0, ""],
        ["n", "Adjustments", 1, 1, "=B4*2"],
        ["p", "North", "Units", "7"]
    ]);
    let (wire, row) = live
        .apply_semantic_patch_journaled(&ops.to_string(), 2000, 22)
        .unwrap();
    assert_eq!(
        parse(&wire),
        expected_diff(2, vec![(kpi(&digest, NORTH), 15., 26.)])
    );
    let expected = RowDelta {
        tx_id: 2,
        clock_ms: 2000,
        seed: 22,
        ops: vec![
            set(NORTH, 4, 2, "6"),
            set(NORTH, 10, 4, ""),
            set(NORTH, 11, 5, "=B4*2"),
            set(NORTH, 4, 2, "7"),
        ],
    };
    assert_eq!(row, expected);
    store.append(&row).unwrap();
    let (wire, empty) = live.apply_semantic_patch_journaled("[]", 3000, 33).unwrap();
    assert_eq!(parse(&wire), expected_diff(3, vec![]));
    assert_eq!(
        empty,
        RowDelta {
            tx_id: 3,
            clock_ms: 3000,
            seed: 33,
            ops: vec![]
        }
    );
    store.append(&empty).unwrap();
    drop(store);

    let rows = SqliteStore::open(&path).unwrap().load().unwrap();
    assert_eq!(rows, vec![load, expected, empty]);
    let mut restored = schema();
    for row in rows {
        let (_, replayed) = restored
            .apply_batch(row.ops.clone(), row.clock_ms, row.seed)
            .unwrap();
        assert_eq!(replayed, row);
    }
    assert!(restored.apply_semantic_patch("[]", 4000, 44).is_err());
    let rebound = restored.describe_model(1500).unwrap();
    assert_eq!(rebound, live.describe_model(1500).unwrap());
    let rebound_kpi = kpi(&parse(&rebound), NORTH);
    for book in [&live, &restored] {
        assert_eq!(book.cell_value(1, 10, 4).unwrap(), CellValue::Blank);
        assert_eq!(
            book.cell_input(NORTH, 11, 5).unwrap().as_deref(),
            Some("=B4*2")
        );
        assert_eq!(book.cell_value(1, 11, 5).unwrap(), CellValue::Number(14.));
        assert_eq!(book.cell_value(1, 7, 2).unwrap(), CellValue::Number(26.));
    }
    let next = r#"[["n","Adjustments",0,1,"5"]]"#;
    for book in [&mut live, &mut restored] {
        let (wire, row) = book.apply_semantic_patch_journaled(next, 4000, 44).unwrap();
        assert_eq!(row.ops, vec![set(NORTH, 10, 5, "5")]);
        assert_eq!(
            parse(&wire),
            expected_diff(4, vec![(rebound_kpi, 26., 29.)])
        );
    }
}
