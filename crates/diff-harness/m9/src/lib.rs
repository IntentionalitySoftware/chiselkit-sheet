//! M9 register driver: one blank pristine IronCalc book, Sheet1 inputs, every populated cell back.
//! `"cut": false` measures pristine; `"cut": true` applies the register's oracle-side cut and the
//! cancellation rule (register::oracle_formula). An optional `"rule"` overrides the rule alone.

use ironcalc_base::{cell::CellValue, mock_time, types::CellType, Model};
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

#[path = "../../register.rs"]
pub mod register;

fn name(row: i32, col: i32) -> String {
    let (mut n, mut letters) = (col, Vec::new());
    while n > 0 {
        letters.push(b'A' + ((n - 1) % 26) as u8);
        n = (n - 1) / 26;
    }
    letters.reverse();
    format!("{}{row}", String::from_utf8(letters).unwrap())
}

fn address(reference: &str) -> (i32, i32) {
    let split = reference.find(|c: char| c.is_ascii_digit()).unwrap();
    let col = reference[..split]
        .bytes()
        .fold(0, |n, b| n * 26 + i32::from(b - b'A' + 1));
    (reference[split..].parse().unwrap(), col)
}

fn value(model: &Model, row: i32, col: i32) -> Value {
    match (
        model.get_cell_type(0, row, col).unwrap(),
        model.get_cell_value_by_index(0, row, col).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => json!(["blank"]),
        (CellType::Number, CellValue::Number(n)) => json!(["number", format!("{:016x}", n.to_bits())]),
        (CellType::Text, CellValue::String(s)) => json!(["text", s]),
        (CellType::LogicalValue, CellValue::Boolean(b)) => json!(["boolean", b]),
        (CellType::ErrorValue, CellValue::String(s)) => json!(["error", s]),
        bad => panic!("inconsistent upstream cell {bad:?}"),
    }
}

pub fn evaluate(request: &str) -> String {
    let req: Value = serde_json::from_str(request).unwrap();
    let cut = req["cut"].as_bool().unwrap();
    let rule = req.get("rule").map_or(cut, |r| r.as_bool().unwrap());
    mock_time::set_mock_time(0);
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    let mut authored = BTreeSet::new();
    for edit in req["cells"].as_array().unwrap() {
        let (row, col) = address(edit[0].as_str().unwrap());
        let input = edit[1].as_str().unwrap();
        let input = match (cut.then(|| register::oracle_input(input)).flatten(), rule) {
            (Some(literal), _) => literal.to_owned(),
            (None, true) => {
                register::cancellation_rewrite(input).unwrap_or_else(|| input.to_owned())
            }
            (None, false) => input.to_owned(),
        };
        authored.insert((row, col));
        model.set_user_input(0, row, col, input).unwrap();
    }
    model.evaluate();
    let mut cells = Map::new();
    for c in model.get_all_cells() {
        if c.index != 0 {
            continue;
        }
        let v = value(&model, c.row, c.column);
        if v != json!(["blank"]) || authored.contains(&(c.row, c.column)) {
            cells.insert(name(c.row, c.column), v);
        }
    }
    json!({ "cells": cells }).to_string()
}

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen::prelude::wasm_bindgen(js_name = evaluate)]
pub fn evaluate_wasm(request: &str) -> String {
    evaluate(request)
}
