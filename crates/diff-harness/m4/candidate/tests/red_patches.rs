use base64::{engine::general_purpose::STANDARD, Engine};
use engine_core::{CellValue, Edit, RowDelta, Workbook};
use engine_store::SqliteStore;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

type Cell<'a> = (u32, i32, i32, &'a str);

fn edits(cells: &[Cell<'_>]) -> Vec<Edit> {
    cells
        .iter()
        .map(|&(sheet_id, row, col, input)| Edit::Set {
            sheet_id,
            row,
            col,
            input: input.into(),
        })
        .collect()
}

fn book(sheets: &[(u32, &str)], names: &[(&str, &str)]) -> Workbook {
    Workbook::with_schema(
        &sheets
            .iter()
            .map(|&(id, s)| (id, s.into()))
            .collect::<Vec<_>>(),
        &names
            .iter()
            .map(|&(n, s)| (n.into(), s.into()))
            .collect::<Vec<_>>(),
    )
    .unwrap()
}

fn parse(s: &str) -> Value {
    serde_json::from_str(s).unwrap()
}

fn describe(b: &Workbook) -> Value {
    parse(&b.describe_model(1500).unwrap())
}

fn bind(b: &Workbook, key: Value) -> Value {
    parse(&b.resolve_binding(&key.to_string()).unwrap())
}

fn patch(b: &mut Workbook, ops: Value, clock: i64, seed: u64) -> (Value, RowDelta) {
    let (wire, delta) = b
        .apply_semantic_patch_journaled(&ops.to_string(), clock, seed)
        .unwrap();
    (parse(&wire), delta)
}

fn snapshot(b: &Workbook) -> Value {
    let tabs = b.sheet_catalog();
    let mut addrs = b.cell_addresses();
    addrs.sort_unstable();
    json!(addrs
        .into_iter()
        .map(|(s, r, c)| {
            let pos = tabs.iter().position(|(id, _)| *id == s).unwrap() as u32;
            (
                s,
                r,
                c,
                b.cell_input(s, r, c).unwrap(),
                b.cell_value(pos, r, c).unwrap(),
            )
        })
        .collect::<Vec<_>>())
}

fn undeclared(error: &str) {
    let detail = parse(error);
    assert_eq!(detail["code"], "UndeclaredExtent");
    let hint = detail["hint"].as_str().unwrap();
    assert!(
        hint.contains("with_schema") && hint.to_lowercase().contains("named range"),
        "{error}"
    );
}

fn replay(store: &SqliteStore, b: &mut Workbook) {
    for row in store.load().unwrap() {
        let (_, actual) = b
            .apply_batch(row.ops.clone(), row.clock_ms, row.seed)
            .unwrap();
        assert_eq!(actual, row);
    }
}

#[test]
fn final_invalid_operation_leaves_no_state_tx_or_sqlite_delta() {
    let sheets = [(1, "Sheet1"), (71, "Plan's FY")];
    let names = [
        ("Window", "'Plan''s FY'!$C$4:$D$6"),
        ("Factor", "Sheet1!$C$9"),
    ];
    let mut b = book(&sheets, &names);
    let initial = edits(&[
        (1, 9, 3, "0.5"),
        (1, 10, 3, "=Factor+RAND()"),
        (71, 4, 3, "1"),
        (71, 6, 4, "2"),
        (71, 7, 4, "guard row"),
        (71, 6, 5, "guard col"),
    ]);
    let (_, load) = b.apply_batch(initial, 1700000000000, 1).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("patch.sqlite");
    let mut store = SqliteStore::open(&path).unwrap();
    store.append(&load).unwrap();
    let digest = describe(&b);
    let before = snapshot(&b);
    for invalid in [
        json!(["n", "Window", 3, 1, "x"]),
        json!(["n", "Window", 2, 2, "x"]),
        json!(["n", "Window", -1, 0, "x"]),
        json!(["n", "Window", 0, -1, "x"]),
        json!(["n", "Window", 0, 18446744073709551615u64, "x"]),
        json!(["n", "Factor", 0, 1, "x"]),
        json!(["n", "Unknown", 0, 0, "x"]),
        json!(["p", "Plan's FY", "No such parameter", "x"]),
        json!(["n", "Window", 0, 1.5, "x"]),
    ] {
        let ops = json!([
            ["p", "Sheet1", "Factor", "0.75"],
            ["n", "Window", 0, 0, "88"],
            invalid
        ]);
        assert!(
            b.apply_semantic_patch_journaled(&ops.to_string(), 1700000100000, 2)
                .is_err(),
            "{ops}"
        );
        assert_eq!(snapshot(&b), before, "valid prefix leaked: {ops}");
    }
    assert_eq!(describe(&b), digest);
    let (_, mut logged) = patch(
        &mut b,
        json!([
            ["n", "Window", 2, 1, "22"],
            ["p", "Sheet1", "Factor", "-1"],
            ["n", "Window", 0, 0, "33"],
            ["n", "Window", 2, 1, "44"]
        ]),
        1700000200000,
        6,
    );
    let expected = RowDelta {
        tx_id: 2,
        clock_ms: 1700000200000,
        seed: 6,
        ops: edits(&[
            (71, 6, 4, "22"),
            (1, 9, 3, "-1"),
            (71, 4, 3, "33"),
            (71, 6, 4, "44"),
        ]),
    };
    assert_eq!(logged, expected);
    store.append(&logged).unwrap();
    (_, logged) = patch(&mut b, json!([]), 1700000300000, 12);
    let empty = RowDelta {
        tx_id: 3,
        clock_ms: 1700000300000,
        seed: 12,
        ops: vec![],
    };
    assert_eq!(logged, empty);
    store.append(&logged).unwrap();
    drop(store);
    let reopened = SqliteStore::open(&path).unwrap();
    assert_eq!(reopened.load().unwrap(), vec![load, expected, empty]);
    let mut restored = book(&sheets, &names);
    replay(&reopened, &mut restored);
    assert_eq!(snapshot(&restored), snapshot(&b));
    assert_eq!(describe(&restored), describe(&b));
    assert_eq!(
        bind(&restored, json!(["n", "Window"])),
        json!(["n", "Window", 3, 2, true])
    );
    assert_eq!(
        patch(&mut restored, json!([["n", "Window", 2, 1, "77"]]), 9, 11),
        patch(&mut b, json!([["n", "Window", 2, 1, "77"]]), 9, 11)
    );
    assert_eq!(snapshot(&restored), snapshot(&b));
}

#[test]
fn inferred_table_rejects_journaled_writes_even_inside_a_fixed_rectangle() {
    for declared in [false, true] {
        let mut names = vec![("Driver", "Sheet1!$H$1")];
        if declared {
            names.push(("Receipts", "Sheet1!$A$3:$B$4"));
        }
        let mut b = book(&[(1, "Sheet1")], &names);
        b.apply_batch(
            edits(&[
                (1, 1, 8, "3"),
                (1, 2, 1, "Receipt"),
                (1, 2, 2, "Pallets"),
                (1, 3, 1, "RC-81"),
                (1, 3, 2, "7"),
                (1, 4, 1, "RC-82"),
                (1, 4, 2, "11"),
            ]),
            0,
            1,
        )
        .unwrap();
        let d = describe(&b);
        let i = d["t"]
            .as_array()
            .unwrap()
            .iter()
            .position(|t| t == &json!([1, 2, 1, 4, ["Receipt", "Pallets"]]))
            .unwrap();
        let before = snapshot(&b);
        let ops = json!([
            ["p", "Sheet1", "Driver", "88"],
            ["t", i, "Pallets", 1, "13"]
        ]);
        undeclared(
            &b.apply_semantic_patch_journaled(&ops.to_string(), 1, 2)
                .unwrap_err(),
        );
        assert_eq!(snapshot(&b), before);
        let (op, expected) = if declared {
            (
                json!([["n", "Receipts", 1, 1, "13"]]),
                edits(&[(1, 4, 2, "13")]),
            )
        } else {
            (
                json!([["p", "Sheet1", "Driver", "88"]]),
                edits(&[(1, 1, 8, "88")]),
            )
        };
        let (_, delta) = patch(&mut b, op, 1, 2);
        assert_eq!(delta.tx_id, 2);
        assert_eq!(delta.ops, expected);
    }
}

#[test]
fn durable_keys_rebind_across_rename_row_reorder_and_restore() {
    let sheets = [(1, "Sheet1"), (91, "North"), (7, "South")];
    let names = [("ResultWindow", "North!$B$4:$B$7")];
    let mut b = book(&sheets, &names);
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("keys.sqlite");
    let mut store = SqliteStore::open(&path).unwrap();
    let (_, load) = b
        .apply_batch(
            edits(&[
                (91, 4, 1, "Net"),
                (91, 4, 2, "=11"),
                (91, 7, 1, "Loss"),
                (91, 7, 2, "=22"),
                (7, 4, 1, "Net"),
                (7, 4, 2, "=33"),
                (7, 10, 1, "Units"),
                (7, 10, 2, "44"),
                (91, 10, 1, "Units"),
                (91, 10, 2, "55"),
            ]),
            0,
            1,
        )
        .unwrap();
    store.append(&load).unwrap();
    let old = describe(&b);
    let check = |b: &Workbook,
                 digest: &Value,
                 label: &str,
                 sheet: u32,
                 title: &str,
                 row: i32,
                 kind: &str| {
        let e = json!([label, sheet, row, 2]);
        let index = digest[kind]
            .as_array()
            .unwrap()
            .iter()
            .position(|v| *v == e)
            .unwrap();
        assert_eq!(
            bind(b, json!([kind, sheet, label])),
            json!([kind, index, title, label])
        );
    };
    check(&b, &old, "Net", 91, "North", 4, "k");
    check(&b, &old, "Net", 7, "South", 4, "k");
    check(&b, &old, "Units", 91, "North", 10, "p");
    check(&b, &old, "Units", 7, "South", 10, "p");
    let (_, changes) = b
        .apply_batch(edits(&[(91, 4, 1, "Profit"), (91, 7, 1, "Net")]), 1, 2)
        .unwrap();
    store.append(&changes).unwrap();
    assert!(b.describe_model(1).is_err());
    check(&b, &old, "Net", 91, "North", 4, "k");
    let before = snapshot(&b);
    let ops = r#"[["p","South","Units","99"],["k","South","Net","=14"]]"#;
    undeclared(&b.apply_semantic_patch(ops, 2, 3).unwrap_err());
    assert_eq!(snapshot(&b), before);
    let (_, retained) = patch(&mut b, json!([["n", "ResultWindow", 0, 0, "=14"]]), 2, 3);
    assert_eq!(retained.ops, edits(&[(91, 4, 2, "=14")]));
    store.append(&retained).unwrap();
    drop(store);
    let mut restored = book(&sheets, &names);
    replay(&SqliteStore::open(&path).unwrap(), &mut restored);
    for x in [&mut b, &mut restored] {
        let new = describe(x);
        check(x, &new, "Net", 91, "North", 7, "k");
        check(x, &new, "Profit", 91, "North", 4, "k");
        check(x, &new, "Net", 7, "South", 4, "k");
        assert!(x.resolve_binding(r#"["k",91,"Loss"]"#).is_err());
        assert!(x
            .apply_semantic_patch(r#"[["k","North","Loss","99"]]"#, 3, 4)
            .is_err());
        let before = snapshot(x);
        undeclared(&x.apply_semantic_patch_journaled(ops, 3, 4).unwrap_err());
        assert_eq!(snapshot(x), before);
        let (_, rebound) = patch(
            x,
            json!([
                ["n", "ResultWindow", 3, 0, "=17"],
                ["p", "South", "Units", "88"]
            ]),
            3,
            4,
        );
        assert_eq!(rebound.ops, edits(&[(91, 7, 2, "=17"), (7, 10, 2, "88")]));
        assert_eq!(rebound.tx_id, 4);
    }
    assert_eq!(snapshot(&b), snapshot(&restored));
}

#[test]
fn same_sheet_label_and_duplicate_header_collisions_fail_closed() {
    let mut b = book(&[(1, "Sheet1")], &[]);
    b.apply_batch(
        edits(&[
            (1, 4, 1, "Net"),
            (1, 4, 2, "=1"),
            (1, 7, 1, "Net"),
            (1, 7, 2, "=2"),
            (1, 10, 1, "Units"),
            (1, 10, 2, "3"),
            (1, 13, 1, "Units"),
            (1, 13, 2, "4"),
            (1, 20, 1, "X"),
            (1, 20, 2, "X"),
            (1, 21, 1, "1"),
            (1, 21, 2, "2"),
        ]),
        0,
        1,
    )
    .unwrap();
    let digest = describe(&b);
    let tables = digest["t"].as_array().unwrap();
    let before = snapshot(&b);
    for (kind, label) in [("p", "Units"), ("k", "Net")] {
        assert!(b
            .resolve_binding(&json!([kind, 1, label]).to_string())
            .is_err());
        assert!(b
            .apply_semantic_patch(&json!([[kind, "Sheet1", label, "9"]]).to_string(), 0, 1)
            .is_err());
    }
    for (index, t) in tables.iter().enumerate() {
        if t[4]
            .as_array()
            .unwrap()
            .iter()
            .filter(|h| *h == "X")
            .count()
            > 1
        {
            assert!(b
                .apply_semantic_patch(&json!([["t", index, "X", 0, "9"]]).to_string(), 0, 1)
                .is_err());
        }
    }
    assert_eq!(snapshot(&b), before);
    assert_eq!(patch(&mut b, json!([]), 0, 1).0["tx"], 2);
    for (row, col, kind, authored) in [
        (4, 2, "k", "Net"),
        (7, 2, "k", "Net"),
        (10, 2, "p", "Units"),
        (13, 2, "p", "Units"),
        (21, 1, "p", "X"),
        (21, 2, "p", "X"),
    ] {
        let preserves_label = |s: &Value| {
            s.as_str().is_some_and(|v| {
                v.split(|c: char| !c.is_alphanumeric())
                    .any(|v| v == authored)
            })
        };
        let scalar = digest[kind]
            .as_array()
            .unwrap()
            .iter()
            .enumerate()
            .any(|(i, p)| {
                p[1] == 1
                    && p[2] == row
                    && p[3] == col
                    && preserves_label(&p[0])
                    && digest[kind]
                        .as_array()
                        .unwrap()
                        .iter()
                        .filter(|x| x[0] == p[0] && x[1] == 1)
                        .count()
                        == 1
                    && bind(&b, json!([kind, 1, p[0]])) == json!([kind, i, "Sheet1", p[0]])
            });
        let table = tables.iter().any(|t| {
            let fields = t[4].as_array().unwrap();
            let j = col - t[2].as_i64().unwrap();
            t[0] == 1
                && t[1].as_i64().unwrap() < row
                && row <= t[3].as_i64().unwrap()
                && usize::try_from(j)
                    .ok()
                    .and_then(|j| fields.get(j))
                    .is_some_and(|field| {
                        field == authored && fields.iter().filter(|v| *v == field).count() == 1
                    })
        });
        assert!(
            scalar || table,
            "no unambiguous read route for {authored} at ({row},{col})"
        );
    }
}

#[test]
fn arithmetic_name_is_not_a_reference_to_an_operator_named_tab() {
    let mut b = book(
        &[(1, "Sheet1"), (91, "1+Sheet1")],
        &[
            ("Computed", "1+Sheet1!$B$2"),
            ("Driver", "Sheet1!$B$2"),
            ("LiteralTab", "'1+Sheet1'!$B$2"),
        ],
    );
    b.apply_batch(
        edits(&[(1, 2, 2, "10"), (91, 2, 2, "30"), (1, 5, 2, "=Computed")]),
        0,
        1,
    )
    .unwrap();
    assert_eq!(b.cell_value(0, 5, 2).unwrap(), CellValue::Number(11.));
    let cat = describe(&b);
    assert_eq!(
        bind(&b, json!(["n", "LiteralTab"])),
        json!(["n", "LiteralTab", 1, 1, true])
    );
    let binding = b.resolve_binding(r#"["n","Computed"]"#);
    let before = snapshot(&b);
    let batch = b.apply_semantic_patch_journaled(
        r#"[["n","Driver",0,0,"55"],["n","Computed",0,0,"66"]]"#,
        1,
        2,
    );
    assert!(
        binding.is_err() && batch.is_err(),
        "arithmetic is not a writable rectangle: binding={binding:?}, batch={batch:?}"
    );
    assert_eq!(snapshot(&b), before);
    assert!(!cat["p"]
        .as_array()
        .unwrap()
        .iter()
        .any(|p| p[0] == "Computed"));
    assert_eq!(
        patch(&mut b, json!([["n", "LiteralTab", 0, 0, "99"]]), 1, 2)
            .1
            .ops,
        edits(&[(91, 2, 2, "99")])
    );
}

#[test]
fn named_patch_after_first_description_failed_must_not_commit_unscoped_outputs() {
    let mut b = book(&[(1, "Sheet1")], &[("Driver", "Sheet1!$A$1")]);
    b.apply_batch(
        edits(&[(1, 1, 1, "3"), (1, 4, 1, "Total"), (1, 4, 2, "=Driver*2")]),
        0,
        1,
    )
    .unwrap();
    assert!(b.describe_model(1).is_err());
    let before = snapshot(&b);
    let ops = json!([["n", "Driver", 0, 0, "6"]]);
    let res = b.apply_semantic_patch_journaled(&ops.to_string(), 1, 2);
    assert!(res.is_err(), "no successful description; returned {res:?}");
    assert_eq!(snapshot(&b), before);
    let d = describe(&b);
    assert_eq!(d["k"], json!([["Total", 1, 4, 2]]));
    let (wire, _) = patch(&mut b, ops, 1, 2);
    assert_eq!(wire["tx"], 2);
    assert_eq!(wire["k"][0], json!([0]));
}

#[test]
fn replay_restores_values_not_description_handles() {
    let sheets = [(1, "Sheet1")];
    let names = [("Driver", "Sheet1!$A$1")];
    let mut original = book(&sheets, &names);
    let (_, load) = original
        .apply_batch(edits(&[(1, 1, 1, "3")]), 0, 1)
        .unwrap();
    let cat = describe(&original);
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("session.sqlite");
    SqliteStore::open(&path).unwrap().append(&load).unwrap();
    let mut restored = book(&sheets, &names);
    replay(&SqliteStore::open(&path).unwrap(), &mut restored);
    let before = snapshot(&original);
    for ops in ["[]", r#"[["n","Driver",0,0,"7"]]"#] {
        assert!(restored.apply_semantic_patch(ops, 1, 2).is_err());
        assert_eq!(snapshot(&restored), before);
    }
    assert_eq!(describe(&restored), cat);
    assert!(restored.describe_model(1).is_err());
    assert_eq!(patch(&mut restored, json!([]), 1, 2).0["tx"], 2);
}

#[test]
fn named_binding_keeps_the_canonical_unicode_schema_key() {
    let mut b = book(
        &[(1, "Sheet1")],
        &[("Taríf", "Sheet1!$D$4:$E$5"), ("Maße", "Sheet1!$C$1")],
    );
    b.apply_batch(edits(&[(1, 4, 4, "1"), (1, 5, 5, "=2")]), 0, 1)
        .unwrap();
    describe(&b);
    let (_, change) = patch(&mut b, json!([["n", "MASSE", 0, 0, "9"]]), 1, 2);
    assert_eq!(change.ops, edits(&[(1, 1, 3, "9")]));
    let a = bind(&b, json!(["n", "TARÍF"]));
    let bkey = bind(&b, json!(["n", "MASSE"]));
    assert_eq!(
        (&a, &bkey),
        (
            &json!(["n", "Taríf", 2, 2, false]),
            &json!(["n", "Maße", 1, 1, true])
        )
    );
    for key in [a, bkey] {
        assert_eq!(bind(&b, json!(["n", key[1]])), key);
    }
}

#[test]
fn live_spill_children_are_outputs_not_writable_facade_inputs() {
    let mut b = book(
        &[(1, "Sheet1")],
        &[("Member", "Sheet1!$A$2"), ("Window", "Sheet1!$A$2:$B$3")],
    );
    b.apply_batch(edits(&[(1, 1, 1, "=SEQUENCE(3)")]), 0, 1)
        .unwrap();
    assert_eq!(b.cell_value(0, 2, 1).unwrap(), CellValue::Number(2.));
    assert_eq!(b.cell_input(1, 2, 1).unwrap(), None);
    let d = describe(&b);
    let member = bind(&b, json!(["n", "Member"]));
    let window = bind(&b, json!(["n", "Window"]));
    let offered = d["p"].as_array().unwrap().iter().any(|p| p[0] == "Member");
    patch(&mut b, json!([["n", "Window", 0, 0, "99"]]), 1, 2);
    assert_eq!(
        b.cell_value(0, 1, 1).unwrap(),
        CellValue::Error("#SPILL!".into())
    );
    assert_eq!(
        (member, window, offered),
        (
            json!(["n", "Member", 1, 1, false]),
            json!(["n", "Window", 2, 2, false]),
            false
        )
    );
}

#[test]
fn valid_equivalent_schema_rectangles_bind_to_the_same_corners() {
    let mut misses = vec![];
    for expr in [
        "Sheet1!$B$2:$C$3",
        "(Sheet1!$B$2:$C$3)",
        "= Sheet1!$B$2:$C$3",
    ] {
        let mut b = book(&[(1, "Sheet1")], &[("Window", expr)]);
        b.apply_batch(
            edits(&[(1, 2, 2, "1"), (1, 3, 3, "3"), (1, 8, 2, "=SUM(Window)")]),
            0,
            1,
        )
        .unwrap();
        assert_eq!(b.cell_value(0, 8, 2).unwrap(), CellValue::Number(4.));
        describe(&b);
        let result = b.apply_semantic_patch_journaled(
            r#"[["n","Window",0,0,"5"],["n","Window",1,1,"7"]]"#,
            1,
            2,
        );
        match result {
            Ok((_, delta)) => {
                assert_eq!(delta.ops, edits(&[(1, 2, 2, "5"), (1, 3, 3, "7")]));
                assert_eq!(b.cell_value(0, 8, 2).unwrap(), CellValue::Number(12.));
            }
            Err(e) => misses.push((expr, e)),
        }
    }
    assert!(misses.is_empty(), "valid rectangles refused: {misses:?}");
}

fn tagged(n: f64) -> Value {
    json!(["number", format!("{:016x}", n.to_bits())])
}

fn omitted(rows: &[Value]) -> Value {
    let mut h = Sha256::new();
    for row in rows {
        h.update(row.to_string().as_bytes());
        h.update(b"\n");
    }
    json!([rows.len(), STANDARD.encode(h.finalize())])
}

#[test]
fn exact_kpi_pairs_and_omitted_hash_use_both_endpoints_numeric_order_and_utf8() {
    let mut b = book(
        &[(1, "Sheet1"), (90, "Source"), (7, "Calc")],
        &[("Driver", "Source!$A$1")],
    );
    let message = "révisé \"α\"";
    b.apply_batch(
        edits(&[
            (90, 1, 1, "0.3"),
            (90, 3, 1, "=Driver"),
            (7, 12, 1, "=Driver"),
            (7, 2, 1, "=Driver"),
            (7, 4, 1, "=IF(Driver<0,\"révisé \"\"α\"\"\",TRUE)"),
            (1, 4, 2, "Exact"),
            (1, 4, 3, "=Driver"),
            (1, 7, 2, "Status"),
            (1, 7, 3, "=IF(Driver<0,1/0,TRUE)"),
        ]),
        0,
        1,
    )
    .unwrap();
    let d = describe(&b);
    let k = d["k"].as_array().unwrap();
    let exact = k
        .iter()
        .position(|v| v == &json!(["Exact", 1, 4, 3]))
        .unwrap();
    let status = k
        .iter()
        .position(|v| v == &json!(["Status", 1, 7, 3]))
        .unwrap();
    let a = 0.3_f64;
    let z = f64::from_bits(a.to_bits() + 1);
    let (wire, _) = patch(&mut b, json!([["n", "Driver", 0, 0, z.to_string()]]), 1, 2);
    let bytes: Vec<u8> = [a, z].into_iter().flat_map(f64::to_be_bytes).collect();
    assert_eq!(
        wire,
        json!({"tx":2,"k":[[exact],STANDARD.encode(bytes)],"other":omitted(&[
            json!([7,2,1,tagged(a),tagged(z)]),json!([7,12,1,tagged(a),tagged(z)]),
            json!([90,3,1,tagged(a),tagged(z)])
        ])})
    );
    let (wire, _) = patch(&mut b, json!([["n", "Driver", 0, 0, "-1"]]), 2, 3);
    let mut pairs = [
        (exact, json!([tagged(z), tagged(-1.)])),
        (status, json!([["boolean", true], ["error", "#DIV/0!"]])),
    ];
    pairs.sort_by_key(|(i, _)| *i);
    assert_eq!(
        wire,
        json!({"tx":3,"k":[[pairs[0].0,pairs[1].0],[pairs[0].1,pairs[1].1]],"other":omitted(&[
            json!([7,2,1,tagged(z),tagged(-1.)]),json!([7,4,1,["boolean",true],["text",message]]),
            json!([7,12,1,tagged(z),tagged(-1.)]),json!([90,3,1,tagged(z),tagged(-1.)])
        ])})
    );
}
