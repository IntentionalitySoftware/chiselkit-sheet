use super::{Book, Session, Sessions};
use engine_core::{CellValue, Workbook};
use ironcalc::base::cell::CellValue as Evaluated;
use ironcalc::base::types::{DefinedName, Table};
use ironcalc::base::Model;
use serde_json::{json, Value};

#[derive(Clone, Copy, Debug)]
enum Kind {
    Cell,
    Computed,
    Lambda,
}

fn definitions(slot: usize) -> Vec<DefinedName> {
    let mut names = Vec::new();
    for sheet_id in [None, Some(1), Some(91)] {
        for hidden in [false, true] {
            for kind in [Kind::Cell, Kind::Computed, Kind::Lambda] {
                names.push(DefinedName {
                    name: ["Input_Mix", "INPUT_MIX"][slot].into(),
                    sheet_id,
                    hidden,
                    formula: match kind {
                        Kind::Cell => format!("Sheet1!$A${}", slot + 1),
                        Kind::Computed => format!("{}+10", slot + 1),
                        Kind::Lambda => format!("LAMBDA(x,x+{})", slot + 1),
                    },
                    comment: String::new(),
                });
            }
        }
    }
    names
}

fn check(source: &Model, names: &[&DefinedName], table: bool, sheet: Option<(u32, &str)>) {
    let mut file = source.workbook.clone();
    file.defined_names = names.iter().map(|n| (*n).clone()).collect();
    file.lambda_defined_names_to_named_functions();
    if table {
        let table = Table {
            name: "Input_Mix".into(),
            display_name: "Input_Mix".into(),
            sheet_name: "Sheet1".into(),
            reference: "F1:F2".into(),
            totals_row_count: 0,
            header_row_count: 1,
            header_row_dxf_id: None,
            data_dxf_id: None,
            totals_row_dxf_id: None,
            columns: vec![Default::default()],
            style_info: Default::default(),
            has_filters: false,
        };
        file.tables.insert(table.name.clone(), table);
    }
    let reference = sheet.map_or_else(
        || "input_Mix".to_owned(),
        |(_, tab)| format!("'{tab}'!input_Mix"),
    );
    let mut evaluator = Model::from_workbook(file.clone(), "en").unwrap();
    let context = sheet.map_or_else(
        || names.first().and_then(|n| n.sheet_id).unwrap_or(1),
        |(id, _)| id,
    );
    let tab = file
        .get_worksheet_ids()
        .iter()
        .position(|id| *id == context)
        .unwrap() as u32;
    evaluator
        .set_user_input(tab, 3, 4, format!("={reference}"))
        .unwrap();
    evaluator
        .set_user_input(tab, 3, 5, "=input_Mix(20)".into())
        .unwrap();
    evaluator.evaluate();
    let observed = evaluator.get_cell_value_by_index(tab, 3, 4).unwrap();

    let mut sessions = Sessions::default();
    let book = Workbook::from_import(file, 0, 0).unwrap();
    sessions.books.insert(
        "test".into(),
        Session {
            book: Book::new(book),
            base_id: "id".into(),
            calc: Default::default(),
            pending: None,
            #[cfg(feature = "work_counters")]
            work: Value::Null,
        },
    );
    let mut call = |q: Value| -> Value {
        serde_json::from_slice(&sessions.call(q.to_string().as_bytes(), &[])).unwrap()
    };
    let inspection = call(json!({"op":"inspect","handle":"test"}));
    let entries = inspection["ok"]["names"].as_array().unwrap();
    assert_eq!(entries.len(), names.len());
    for n in names {
        assert!(
            entries.contains(&json!({"name":n.name, "scope":n.sheet_id,
            "definition":n.formula, "hidden":n.hidden})),
            "{inspection} vs {n:?}"
        );
    }
    let mut candidates = names.to_vec();
    let mut table_visible = table;
    if let Some((id, _)) = sheet {
        let local: Vec<_> = names
            .iter()
            .copied()
            .filter(|n| n.sheet_id == Some(id))
            .collect();
        if local.is_empty() {
            candidates.retain(|n| n.sheet_id.is_none());
        } else {
            candidates = local;
            table_visible = false;
        }
    }
    let resolution = call(json!({"op":"resolve","handle":"test","ref":reference}));
    let edit = call(
        json!({"op":"apply","handle":"test","clock_ms":"0","seed":"1",
        "edits":[{"ref":"B1","input":"99"},{"ref":reference,"input":"88"}]}),
    );
    let book = &sessions.books["test"].book;
    let cell = |row, col| book.cell_value(0, row, col).unwrap();
    let error = match candidates.as_slice() {
        [] if table_visible => "NonRangeName",
        [] => "MissingName",
        [_] if table_visible => "AmbiguousName",
        [n] if n.formula.starts_with("LAMBDA(") => {
            let result = evaluator.get_cell_value_by_index(tab, 3, 5).unwrap();
            let increment = if n.name == "Input_Mix" { 1.0 } else { 2.0 };
            assert_eq!(result, Evaluated::Number(20.0 + increment));
            "NonRangeName"
        }
        [n] if n.formula.contains('+') => {
            assert_eq!(
                observed,
                Evaluated::Number(if n.name == "Input_Mix" { 11.0 } else { 12.0 })
            );
            "NonRangeName"
        }
        [_] => {
            let row = match observed {
                Evaluated::Number(101.0) => 1,
                Evaluated::Number(202.0) => 2,
                _ => panic!("no bound cell: {reference} {names:?} -> {observed:?}"),
            };
            assert_eq!(resolution["ok"]["sheet_id"], 1, "{resolution}");
            assert_eq!(resolution["ok"]["top"], row);
            assert_eq!(resolution["ok"]["left"], 1);
            assert_eq!(edit["ok"]["diff"]["tx_id"], "1", "{edit}");
            assert_eq!(cell(row, 1), CellValue::Number(88.0));
            assert_eq!(
                cell(3 - row, 1),
                CellValue::Number(if row == 1 { 202.0 } else { 101.0 })
            );
            return;
        }
        _ => "AmbiguousName",
    };
    for response in [resolution, edit] {
        assert_eq!(
            response,
            json!({"error":error}),
            "{reference} {names:?} table={table}"
        );
    }
    assert_eq!(cell(1, 2), CellValue::Blank);
    assert_eq!(cell(1, 1), CellValue::Number(101.0));
    assert_eq!(cell(2, 1), CellValue::Number(202.0));
}

#[test]
fn every_authorized_write_matches_the_evaluators_binding() {
    let mut source = Model::new_empty("names", "en", "UTC", "en").unwrap();
    source.insert_sheet("Cost plan", 1, Some(91)).unwrap();
    source.insert_sheet("Other", 2, Some(7)).unwrap();
    source.update_cell_with_number(0, 1, 1, 101.0).unwrap();
    source.update_cell_with_number(0, 2, 1, 202.0).unwrap();
    let right = definitions(1);
    for left in definitions(0) {
        for other in std::iter::once(None).chain(right.iter().map(Some)) {
            let mut names = vec![&left];
            names.extend(other);
            for table in [false, true] {
                for sheet in [
                    None,
                    Some((1, "Sheet1")),
                    Some((91, "Cost plan")),
                    Some((7, "Other")),
                ] {
                    check(&source, &names, table, sheet);
                }
            }
        }
    }
}
