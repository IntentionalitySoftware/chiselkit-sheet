use engine_core::{CellValue, Edit, Workbook};
use serde_json::{json, Value};
use std::process::{Command, Stdio};

type Cell = (u32, i32, i32, String);
const SOURCE: u32 = 89;
const PROOF: u32 = 71;

fn sheets(tab: &str) -> Vec<(u32, String)> {
    vec![
        (1, "Sheet1".into()),
        (SOURCE, tab.into()),
        (PROOF, "Proof".into()),
    ]
}

fn edits(cells: &[Cell]) -> Vec<Edit> {
    cells
        .iter()
        .map(|(id, r, c, v)| Edit::Set {
            sheet_id: *id,
            row: *r,
            col: *c,
            input: v.clone(),
        })
        .collect()
}

fn oracle(
    tabs: &[(u32, String)],
    names: &[(String, String)],
    cells: &[Cell],
    batches: &[Vec<Cell>],
) -> Result<Vec<Value>, String> {
    let exe = std::env::current_exe().unwrap();
    let profile = exe
        .ancestors()
        .find(|dir| {
            matches!(
                dir.file_name().and_then(|s| s.to_str()),
                Some("debug" | "release")
            )
        })
        .expect("run the M4 gate in debug or release");
    let path = profile.join(format!("m4-oracle{}", std::env::consts::EXE_SUFFIX));
    let mut child = Command::new(&path)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap_or_else(|e| panic!("build {} first: {e}", path.display()));
    serde_json::to_writer(
        child.stdin.take().unwrap(),
        &json!({
            "sheets":tabs, "names":names, "cells":cells, "batches":batches,
        }),
    )
    .unwrap();
    let out = child.wait_with_output().unwrap();
    if !out.status.success() {
        return Err(String::from_utf8(out.stderr).unwrap());
    }
    Ok(String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect())
}

fn observation(snap: &Value, id: u32, row: i32, col: i32, before: i32, after: i32) {
    let num = |n: i32| json!(["number", format!("{:016x}", (n as f64).to_bits())]);
    let expected = json!([id, row, col, num(before), num(after)]);
    assert!(
        snap["moved"].as_array().unwrap().contains(&expected),
        "expected upstream observer {expected}, got {}",
        snap["moved"]
    );
}

fn pulse() -> Cell {
    (PROOF, 1, 8, "1".into())
}

fn fixed(tab: &str, name: &str, expr: &str, top: i32, left: i32, height: i32, width: i32) {
    let tabs = sheets(tab);
    let names = vec![(name.to_owned(), expr.to_owned())];
    let mut cells = vec![];
    let mut raw = vec![];
    let mut patch = vec![];
    let mut offsets = vec![
        (0, 0),
        (0, (width - 1).min(2)),
        ((height - 1).min(1), 0),
        ((height - 1).min(1), (width - 1).min(2)),
    ];
    offsets.sort();
    offsets.dedup();
    let mut observers = vec![];
    for (i, (dr, dc)) in offsets.into_iter().enumerate() {
        let (r, c) = (top + dr, left + dc);
        let old = 23 + i as i32 * 14;
        let new = 100 + old;
        for (id, v) in [(SOURCE, old), (1, old + 300), (PROOF, old + 400)] {
            cells.push((id, r, c, v.to_string()));
        }
        raw.push((SOURCE, r, c, new.to_string()));
        patch.push(json!(["n", name, dr, dc, new.to_string()]));
        let read = if (height, width) == (1, 1) {
            name.to_owned()
        } else {
            format!("INDEX({name},{},{})", dr + 1, dc + 1)
        };
        for (id, row) in [(1, 9), (PROOF, 13)] {
            let col = 10 + i as i32;
            cells.push((id, row, col, format!("={read}")));
            observers.push((id, row, col, old, new));
        }
    }
    // ROWS/COLUMNS and scalar INDEX observers never enumerate whole rows/columns.
    for (col, function) in [(5, "ROWS"), (6, "COLUMNS")] {
        cells.push((PROOF, 7, col, format!("={function}({name})+$H$1")));
    }
    let snapshots = oracle(&tabs, &names, &cells, &[vec![pulse()], raw.clone()]).unwrap();
    observation(&snapshots[1], PROOF, 7, 5, height, height + 1);
    observation(&snapshots[1], PROOF, 7, 6, width, width + 1);
    for &(id, r, c, old, new) in &observers {
        observation(&snapshots[2], id, r, c, old, new);
    }

    let mut b = Workbook::with_schema(&tabs, &names).unwrap();
    b.apply_batch(edits(&cells), 0, 1).unwrap();
    let cat: Value = serde_json::from_str(&b.describe_model(1500).unwrap()).unwrap();
    assert!(cat["n"].as_array().unwrap().contains(&json!([name, expr])));
    let binding = b.resolve_binding(&json!(["n", name]).to_string());
    for (dr, dc) in [(height, 0), (0, width), (-1, 0)] {
        assert!(b
            .apply_semantic_patch(&json!([["n", name, dr, dc, "99"]]).to_string(), 1, 2)
            .is_err());
    }
    let applied = b.apply_semantic_patch_journaled(&json!(patch).to_string(), 1, 2);
    let offers_named_scalar = cat["p"]
        .as_array()
        .unwrap()
        .contains(&json!([name, SOURCE, top, left]));
    assert!(binding.is_ok() && applied.is_ok(),
        "{expr:?}: upstream fixed {height}x{width} at {tab}!({top},{left}); named scalar offered={offers_named_scalar}, binding={binding:?}, patch={applied:?}");
    assert_eq!(
        serde_json::from_str::<Value>(&binding.unwrap()).unwrap(),
        json!(["n", name, height, width, true])
    );
    let (_, delta) = applied.unwrap();
    assert_eq!(delta.tx_id, 2);
    assert_eq!(delta.ops, edits(&raw), "{expr:?}");
    if (height, width) == (1, 1) {
        assert!(offers_named_scalar);
    }
    for (id, r, c, _, new) in observers {
        let index = tabs.iter().position(|(sid, _)| *sid == id).unwrap() as u32;
        assert_eq!(
            b.cell_value(index, r, c).unwrap(),
            CellValue::Number(new as f64)
        );
    }
}

#[test]
fn fixed_rectangles_follow_the_qualified_tab() {
    for (tab, name, expr) in [
        ("1+Sheet1", "Window", "'1+Sheet1'!$B$2:$D$3"),
        ("Été d'Ouest", "Taríf", "'Été d''Ouest'!$B$2:$D$3"),
        ("東部", "Window", "東部!$D$3:$B$2"),
        ("R1C1", "R1C1_driver", "'R1C1'!$B$2:$D$3"),
        ("Maße", "Window", "MASSE!$B$2:$D$3"),
        ("North", "Window", "= ( North!$B$2:$D$3 ) "),
        ("North", "Window", "North!B2:D3"),
    ] {
        fixed(tab, name, expr, 2, 2, 2, 3);
    }
}

#[test]
fn whole_rows_and_columns_allow_bounded_member_edits() {
    fixed("North", "Band", "North!$2:$3", 2, 1, 2, 16_384);
    fixed("North", "Band", "North!$B:$D", 1, 2, 1_048_576, 3);
}

#[test]
fn installed_parenthesized_rectangle_is_fixed_without_dollars() {
    fixed("North", "Window", "(North!B2:D3)", 2, 2, 2, 3);
}

#[test]
fn installed_parenthesized_driver_is_fixed_with_one_dollar() {
    fixed("North", "Driver", "(North!$B2)", 2, 2, 1, 1);
}

#[test]
fn formula_relative_and_arithmetic_names_do_not_grant_writes() {
    for (tab, expr, first, second) in [
        ("North", "=North!B2", 32, 48),
        ("1+Sheet1", "1+Sheet1!$B$2", 13, 13),
    ] {
        let tabs = sheets(tab);
        let names = vec![("Driver".into(), expr.to_owned())];
        let cells = vec![
            (1, 2, 2, "12".into()),
            (SOURCE, 2, 2, "79".into()),
            (SOURCE, 10, 11, "32".into()),
            (SOURCE, 14, 11, "48".into()),
            (1, 9, 10, "=Driver+Proof!$H$1".into()),
            (PROOF, 13, 10, "=Driver+$H$1".into()),
        ];
        let snapshots = oracle(&tabs, &names, &cells, &[vec![pulse()]]).unwrap();
        observation(&snapshots[1], 1, 9, 10, first, first + 1);
        observation(&snapshots[1], PROOF, 13, 10, second, second + 1);
        let mut b = Workbook::with_schema(&tabs, &names).unwrap();
        b.apply_batch(edits(&cells), 0, 1).unwrap();
        let cat: Value = serde_json::from_str(&b.describe_model(1500).unwrap()).unwrap();
        assert!(cat["n"]
            .as_array()
            .unwrap()
            .contains(&json!(["Driver", expr])));
        assert!(!cat["p"]
            .as_array()
            .unwrap()
            .iter()
            .any(|p| p[0] == "Driver"));
        assert!(b.resolve_binding(r#"["n","Driver"]"#).is_err());
        assert!(b
            .apply_semantic_patch(r#"[["n","Driver",0,0,"77"]]"#, 1, 2)
            .is_err());
    }
}

#[test]
fn invalid_upstream_schemas_are_not_writable_local_references() {
    for (tab, name, expr, error) in [
        (
            "North",
            "Window",
            "'[Other.xlsx]North'!$B$2",
            "Formula: Invalid defined name formula",
        ),
        (
            "North",
            "Window",
            "[Other.xlsx]North!$B$2",
            "Formula: Invalid defined name formula",
        ),
        ("R1C1", "R1C1", "'R1C1'!$B$2", "Name: Invalid defined name"),
        (
            "R1C1",
            "Window",
            "R1C1!R2C2:R3C3",
            "Formula: Invalid defined name formula",
        ),
        (
            "Maße",
            "Window",
            "(MASSE!$B$2)",
            "Formula: Invalid defined name formula",
        ),
    ] {
        let tabs = sheets(tab);
        let names = vec![(name.to_owned(), expr.to_owned())];
        let rejected = oracle(&tabs, &names, &[], &[]).unwrap_err();
        assert!(rejected.contains(error), "{rejected}");
        assert!(Workbook::with_schema(&tabs, &names).is_err());
    }
    let mut tabs = sheets("Maße");
    tabs.push((90, "Masse".into()));
    let rejected = oracle(&tabs, &[], &[], &[]).unwrap_err();
    assert!(
        rejected.contains("A worksheet already exists with that name"),
        "{rejected}"
    );
    assert!(Workbook::with_schema(&tabs, &[]).is_err());
}
