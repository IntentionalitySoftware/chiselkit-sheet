use engine_core::{CellValue, Edit, Workbook};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::io::{self, BufRead, Write};

#[derive(Deserialize)]
struct Book {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    cells: Vec<(u32, i32, i32, String)>,
}

fn state(book: &Workbook) -> String {
    let catalog = book.sheet_catalog();
    let mut addresses = book.cell_addresses();
    addresses.sort_unstable();
    addresses.dedup();
    let mut hash = Sha256::new();
    for (s, r, c) in addresses {
        let index = catalog.iter().position(|x| x.0 == s).unwrap() as u32;
        let value = book.cell_value(index, r, c).unwrap();
        let raw = book.cell_input(s, r, c).unwrap().filter(|v| !v.is_empty());
        if raw.is_some() || !matches!(value, CellValue::Blank) {
            serde_json::to_writer(&mut hash, &(s, r, c, raw, value)).unwrap();
            hash.update(b"\n");
        }
    }
    format!("{:x}", hash.finalize())
}

fn emit(value: Value) {
    println!("{value}");
    io::stdout().flush().unwrap();
}

fn failure(request: &Value, message: String, mut response: Value) -> Value {
    if request["detail"] == true {
        response["detail"] = Value::String(message);
    }
    response
}

fn empty(data: &Book) -> Workbook {
    Workbook::with_schema(&data.sheets, &data.names).unwrap()
}

fn main() {
    let mut lines = io::stdin().lock().lines();
    let data: Book = serde_json::from_str(&lines.next().unwrap().unwrap()).unwrap();
    let mut book = empty(&data);
    let ops = data
        .cells
        .into_iter()
        .map(|(sheet_id, row, col, input)| Edit::Set {
            sheet_id,
            row,
            col,
            input,
        })
        .collect();
    const CLOCK: i64 = 1_700_000_000_000;
    book.apply_batch(ops, CLOCK, 1).unwrap();
    emit(json!({"state": state(&book)}));
    for line in lines {
        let request: Value = serde_json::from_str(&line.unwrap()).unwrap();
        if let Some(budget) = request.get("describe") {
            let result: Result<String, String> =
                book.describe_model(budget.as_u64().unwrap() as usize);
            emit(match result {
                Ok(text) => json!({"digest": text}),
                Err(message) => failure(&request, message, json!({"error": true})),
            });
        } else {
            let ops = serde_json::to_string(&request["patch"]).unwrap();
            let result: Result<String, String> = book.apply_semantic_patch(&ops, CLOCK, 1);
            emit(match result {
                Ok(text) => json!({"diff": text, "state": state(&book)}),
                Err(message) => failure(
                    &request,
                    message,
                    json!({"error": true, "state": state(&book)}),
                ),
            });
        }
    }
}
