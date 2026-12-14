//! M11 agent-read reference (docs/contracts/m11.md §6): engine-core's own describe_model,
//! trace_cell and verify_integrity on a workbook built from tabs, workbook names and batches of
//! cell inputs, one transaction per batch, after one empty transaction that stands for the hosted
//! workbook's setup write (tabs and names). The first stdin line is the book; each further line is
//! {"describe": budget} | {"trace": [sheet_id, row, col]} | {"integrity": true}.
use engine_core::{Edit, Workbook};
use serde::Deserialize;
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};

#[derive(Deserialize)]
struct Book {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    batches: Vec<Vec<(u32, i32, i32, String)>>,
}

const CLOCK: i64 = 1_740_787_200_000;

fn main() {
    let mut lines = io::stdin().lock().lines();
    let data: Book = serde_json::from_str(&lines.next().unwrap().unwrap()).unwrap();
    let mut book = Workbook::with_schema(&data.sheets, &data.names).unwrap();
    book.apply_batch(Vec::new(), CLOCK, 227).unwrap();
    for batch in data.batches {
        let ops = batch
            .into_iter()
            .map(|(sheet_id, row, col, input)| Edit::Set { sheet_id, row, col, input })
            .collect();
        book.apply_batch(ops, CLOCK, 227).unwrap();
    }
    println!("{}", json!({"ready": true}));
    for line in lines {
        let request: Value = serde_json::from_str(&line.unwrap()).unwrap();
        let answer = if let Some(budget) = request.get("describe") {
            match book.describe_model(budget.as_u64().unwrap() as usize) {
                Ok(text) => json!({"ok": serde_json::from_str::<Value>(&text).unwrap()}),
                Err(text) => json!({"error": serde_json::from_str::<Value>(&text).unwrap_or(Value::String(text))}),
            }
        } else if let Some(cell) = request.get("trace") {
            let cell: (u32, i32, i32) = serde_json::from_value(cell.clone()).unwrap();
            match book.trace_cell(cell) {
                Ok(proof) => json!({"ok": serde_json::to_value(proof).unwrap()}),
                Err(text) => json!({"error": text}),
            }
        } else {
            match book.verify_integrity() {
                Ok(flags) => json!({"ok": serde_json::to_value(flags).unwrap()}),
                Err(text) => json!({"error": text}),
            }
        };
        println!("{answer}");
        io::stdout().flush().unwrap();
    }
}
