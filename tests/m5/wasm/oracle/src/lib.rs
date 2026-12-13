use ironcalc_base::{cell::CellValue, mock_time, types::CellType, Model};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use wasm_bindgen::prelude::*;

#[path = "../../../../../crates/diff-harness/register.rs"]
mod register;

#[derive(Deserialize)]
struct Request {
    batches: Vec<Batch>,
}

#[derive(Deserialize)]
struct Batch {
    ops: Vec<Op>,
    clock_ms: i64,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum Op {
    Set {
        sheet_id: u32,
        row: i32,
        col: i32,
        input: String,
    },
    AddSheet {
        sheet_id: u32,
        name: String,
    },
}

fn value(model: &Model, sheet: u32, row: i32, col: i32) -> Value {
    match (
        model.get_cell_type(sheet, row, col).unwrap(),
        model.get_cell_value_by_index(sheet, row, col).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => json!(["blank"]),
        (CellType::Number, CellValue::Number(n)) => {
            json!(["number", format!("{:016x}", n.to_bits())])
        }
        (CellType::Text, CellValue::String(s)) => json!(["text", s]),
        (CellType::LogicalValue, CellValue::Boolean(b)) => json!(["boolean", b]),
        (CellType::ErrorValue, CellValue::String(s)) => json!(["error", s]),
        bad => panic!("inconsistent upstream cell {bad:?}"),
    }
}

#[wasm_bindgen]
pub fn evaluate(request: &str) -> String {
    let req: Request = serde_json::from_str(request).unwrap();
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    let mut sheets = vec![(1u32, "Sheet1".to_owned())];
    let mut authored = BTreeSet::new();
    let mut rule = register::Cancellation::default();
    for batch in req.batches {
        mock_time::set_mock_time(batch.clock_ms);
        for op in batch.ops {
            match op {
                Op::AddSheet { sheet_id, name } => {
                    model
                        .insert_sheet(&name, sheets.len() as u32, Some(sheet_id))
                        .unwrap();
                    sheets.push((sheet_id, name));
                }
                Op::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } => {
                    let index = sheets.iter().position(|(id, _)| *id == sheet_id).unwrap();
                    if input.is_empty() {
                        authored.remove(&(sheet_id, row, col));
                    } else {
                        authored.insert((sheet_id, row, col));
                    }
                    rule.set_input(&mut model, index as u32, row, col, &input)
                        .unwrap();
                }
            }
        }
        rule.evaluate(&mut model);
    }
    let mut cells = BTreeMap::new();
    for c in model.get_all_cells() {
        let id = sheets[c.index as usize].0;
        let v = value(&model, c.index, c.row, c.column);
        if v == json!(["blank"]) && !authored.contains(&(id, c.row, c.column)) {
            continue;
        }
        cells.insert(
            (id, c.row, c.column),
            json!({"sheet_id":id, "row":c.row, "col":c.column, "value":v}),
        );
    }
    json!({"sheets": sheets, "cells": cells.into_values().collect::<Vec<_>>()}).to_string()
}
