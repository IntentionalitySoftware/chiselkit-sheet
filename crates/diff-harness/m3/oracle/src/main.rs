#[path = "../../../register.rs"]
mod register;
#[path = "../../wire.rs"]
mod wire;

use ironcalc_base::expressions::parser::Node;
use ironcalc_base::{cell::CellValue, mock_time, DefinedNameEntry, Model};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

fn value(book: &Model, sheet: u32, row: i32, col: i32) -> Value {
    use ironcalc_base::types::CellType;
    match (
        book.get_cell_type(sheet, row, col).unwrap(),
        book.get_cell_value_by_index(sheet, row, col).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => json!(["blank"]),
        (CellType::Number, CellValue::Number(n)) => {
            json!(["number", format!("{:016x}", n.to_bits())])
        }
        (CellType::Text, CellValue::String(s)) => json!(["text", s]),
        (CellType::LogicalValue, CellValue::Boolean(b)) => json!(["boolean", b]),
        (CellType::ErrorValue, CellValue::String(e)) => json!(["error", e]),
        bad => panic!("inconsistent oracle read {bad:?}"),
    }
}

fn main() {
    let scenario = wire::scenario();
    mock_time::set_mock_time(wire::CLOCK);
    let mut book = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    assert_eq!(scenario.sheets.first(), Some(&(1, "Sheet1".into())));
    let mut indexes = BTreeMap::new();
    for (i, (id, name)) in scenario.sheets.iter().enumerate() {
        if i != 0 {
            book.insert_sheet(name, i as u32, Some(*id)).unwrap();
        }
        assert!(indexes.insert(*id, i as u32).is_none());
    }
    for (name, formula) in &scenario.names {
        book.new_defined_name(DefinedNameEntry::new(name, formula))
            .unwrap();
    }
    let mut raw = BTreeMap::new();
    for step in scenario.steps {
        if !step.rejected_after.is_empty() {
            assert!(
                step.rejected_after.iter().any(|(id, row, col, _)| {
                    !indexes.contains_key(id)
                        || !(1..=1_048_576).contains(row)
                        || !(1..=16_384).contains(col)
                }),
                "rejected batch needs an invalid sheet or coordinate"
            );
        }
        for (id, row, col, input) in step.cells {
            book.set_user_input(
                indexes[&id],
                row,
                col,
                register::oracle_formula(&input).into_owned(),
            )
            .unwrap();
            if input.is_empty() {
                raw.remove(&(id, row, col));
            } else {
                raw.insert((id, row, col), input);
            }
        }
        book.evaluate();
        let mut addrs: BTreeSet<_> = raw.keys().copied().collect();
        addrs.extend(
            book.get_all_cells()
                .iter()
                .map(|p| (scenario.sheets[p.index as usize].0, p.row, p.column)),
        );
        addrs.extend(step.targets);
        let mut cells = Vec::new();
        let mut spills = Vec::new();
        let mut parse_errors = Vec::new();
        for addr @ (id, row, col) in addrs {
            let index = indexes[&id];
            let input = raw.get(&addr);
            let v = value(&book, index, row, col);
            let formula = book.get_cell_formula(index, row, col).unwrap().is_some();
            let cell = book.workbook.worksheet(index).unwrap().cell(row, col);
            if let Some(f) = cell.as_deref().and_then(|c| c.get_formula()) {
                if matches!(
                    &*book.parsed_formulas[index as usize][f as usize].0,
                    Node::ParseErrorKind { .. }
                ) {
                    parse_errors.push(addr);
                }
            }
            if let Some(ironcalc_base::types::Cell::SpillCell { a, .. }) = cell.as_deref() {
                spills.push((addr, (id, a.0, a.1)));
            }
            if input.is_some() || v != json!(["blank"]) || formula {
                cells.push(json!([id, row, col, input, v, formula]));
            }
        }
        println!(
            "{}",
            json!({"cells":cells,"spills":spills,"parse_errors":parse_errors})
        );
    }
}
