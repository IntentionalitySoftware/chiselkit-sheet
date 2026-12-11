use engine_core::{Edit, Workbook};
use serde::Deserialize;
use serde_json::{json, Value};
use std::io::{self, BufRead};

#[derive(Deserialize)]
struct Batch {
    ops: Vec<Edit>,
    clock_ms: i64,
    seed: u64,
}

#[derive(Deserialize)]
struct Request {
    batches: Vec<Batch>,
    #[serde(default)]
    names: Vec<(String, String)>,
}

fn evaluate(request: Request) -> Value {
    let mut book = Workbook::with_schema(&[(1, "Sheet1".into())], &request.names).unwrap();
    let diffs: Vec<_> = request
        .batches
        .into_iter()
        .map(|b| book.apply_batch(b.ops, b.clock_ms, b.seed).map(|(d, _)| d))
        .collect();
    let sheets = book.sheet_catalog();
    let cells: Vec<_> = book
        .cell_addresses()
        .into_iter()
        .map(|(sheet_id, row, col)| {
            let index = sheets.iter().position(|(id, _)| *id == sheet_id).unwrap() as u32;
            json!({"sheet_id": sheet_id, "row": row, "col": col,
               "value": book.cell_value(index, row, col).unwrap()})
        })
        .collect();
    let flags = book.verify_integrity().unwrap();
    json!({"sheets": sheets, "cells": cells, "diffs": diffs, "integrity": flags})
}

fn main() {
    for line in io::stdin().lock().lines() {
        println!(
            "{}",
            evaluate(serde_json::from_str(&line.unwrap()).unwrap())
        );
    }
}
