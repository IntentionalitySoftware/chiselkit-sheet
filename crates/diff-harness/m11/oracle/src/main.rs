//! M11 structural and format oracle (docs/contracts/m11.md §9): pristine
//! IronCalc driven by JSON lines on stdin, one JSON answer per line.
use ironcalc_base::cell::CellValue;
use ironcalc_base::DefinedNameEntry;
use ironcalc_base::types::{ArrayKind, Cell, CellType};
use ironcalc_base::Model;
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};

fn value(model: &Model, index: u32, row: i32, col: i32) -> Value {
    let kind = model.get_cell_type(index, row, col).unwrap();
    match (kind, model.get_cell_value_by_index(index, row, col).unwrap()) {
        (CellType::Number, CellValue::None) => json!(["blank"]),
        (CellType::Number, CellValue::Number(n)) => json!(["number", format!("{:016x}", n.to_bits())]),
        (CellType::Text, CellValue::String(s)) => json!(["text", s]),
        (CellType::ErrorValue, CellValue::String(e)) => json!(["error", e]),
        (CellType::LogicalValue, CellValue::Boolean(b)) => json!(["boolean", b]),
        (_, CellValue::None) => json!(["blank"]),
        bad => panic!("inconsistent oracle read {bad:?}"),
    }
}

fn spill(model: &Model, index: u32, row: i32, col: i32) -> Value {
    let worksheet = model.workbook.worksheet(index).unwrap();
    if let Some(cell) = worksheet.cell(row, col) {
        if let Cell::ArrayFormula { r: (width, height), kind: ArrayKind::Dynamic, .. } = &*cell {
            let blocked = matches!(model.get_cell_type(index, row, col), Ok(CellType::ErrorValue));
            if (*width, *height) != (1, 1) && !blocked {
                return json!({"rows": height, "cols": width});
            }
        }
    }
    Value::Null
}

fn index_of(model: &Model, sheet_id: u64) -> Result<u32, String> {
    model
        .get_worksheets_properties()
        .iter()
        .position(|p| p.sheet_id as u64 == sheet_id)
        .map(|i| i as u32)
        .ok_or_else(|| format!("no sheet id {sheet_id}"))
}

fn int(request: &Value, key: &str) -> i32 {
    request[key].as_i64().unwrap_or_else(|| panic!("missing {key}")) as i32
}

fn dump(model: &Model) -> Value {
    let sheets: Vec<Value> = model
        .get_worksheets_properties()
        .iter()
        .map(|p| json!([p.sheet_id, p.name]))
        .collect();
    let properties = model.get_worksheets_properties();
    let names: Vec<Value> = model
        .get_defined_name_list()
        .iter()
        .map(|n| json!({"name": n.name, "scope": n.scope.map(|i| properties[i as usize].sheet_id), "definition": n.formula}))
        .collect();
    let mut cells = Vec::new();
    for (index, p) in properties.iter().enumerate() {
        let index = index as u32;
        let mut seen: Vec<(i32, i32)> = model
            .get_all_cells()
            .iter()
            .filter(|c| c.index == index)
            .map(|c| (c.row, c.column))
            .collect();
        seen.sort_unstable();
        seen.dedup();
        for (row, col) in seen {
            let formula = model.get_cell_formula(index, row, col).unwrap();
            let format = model.get_style_for_cell(index, row, col).unwrap().num_fmt;
            cells.push(json!([
                p.sheet_id,
                row,
                col,
                formula,
                value(model, index, row, col),
                model.get_formatted_cell_value(index, row, col).unwrap(),
                if format == "general" { "General".to_string() } else { format },
                spill(model, index, row, col)
            ]));
        }
    }
    json!({"sheets": sheets, "names": names, "cells": cells})
}

fn run(model: &mut Model<'static>, request: &Value) -> Result<Value, String> {
    let op = request["op"].as_str().ok_or("missing op")?;
    let sheet = || index_of(model, request["sheet"].as_u64().unwrap_or(0));
    match op {
        "input" => {
            let s = sheet()?;
            model.set_user_input(s, int(request, "row"), int(request, "col"), request["input"].as_str().unwrap().to_string())?;
        }
        "insertRows" => { let s = sheet()?; model.insert_rows(s, int(request, "at"), int(request, "count"))? }
        "deleteRows" => { let s = sheet()?; model.delete_rows(s, int(request, "at"), int(request, "count"))? }
        "insertColumns" => { let s = sheet()?; model.insert_columns(s, int(request, "at"), int(request, "count"))? }
        "deleteColumns" => { let s = sheet()?; model.delete_columns(s, int(request, "at"), int(request, "count"))? }
        "addSheet" => {
            let index = request["index"].as_u64().map(|i| i as u32).unwrap_or(model.get_worksheets_properties().len() as u32);
            model.insert_sheet(request["name"].as_str().unwrap(), index, request["id"].as_u64().map(|i| i as u32))?
        }
        "renameSheet" => { let s = sheet()?; model.rename_sheet_by_index(s, request["name"].as_str().unwrap())? }
        "deleteSheet" => { let s = sheet()?; model.delete_sheet(s)? }
        "moveSheet" => { let s = sheet()?; model.move_sheet(s, int(request, "index") as u32)? }
        "defineName" => {
            let scope = match request["scope"].as_u64() { Some(id) => Some(index_of(model, id)?), None => None };
            let entry = DefinedNameEntry { name: request["name"].as_str().unwrap().to_string(), scope,
                formula: request["definition"].as_str().unwrap().to_string(), hidden: false, comment: String::new() };
            model.new_defined_name(entry)?
        }
        "deleteName" => {
            let scope = match request["scope"].as_u64() { Some(id) => Some(index_of(model, id)?), None => None };
            model.delete_defined_name(request["name"].as_str().unwrap(), scope)?
        }
        "setFormat" => {
            let s = sheet()?;
            let (row, col) = (int(request, "row"), int(request, "col"));
            let mut style = model.get_style_for_cell(s, row, col)?;
            style.num_fmt = request["format"].as_str().unwrap().to_string();
            model.set_cell_style(s, row, col, &style)?
        }
        "evaluate" => model.evaluate(),
        "dump" => return Ok(dump(model)),
        _ => return Err(format!("unknown op {op}")),
    }
    Ok(Value::Null)
}

fn main() {
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    for line in io::stdin().lock().lines() {
        let request: Value = serde_json::from_str(&line.unwrap()).unwrap();
        let answer = if request["op"] == "new" {
            model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
            json!({"ok": null})
        } else {
            match run(&mut model, &request) {
                Ok(v) => json!({"ok": v}),
                Err(e) => json!({"error": e}),
            }
        };
        println!("{answer}");
        io::stdout().flush().unwrap();
    }
}
