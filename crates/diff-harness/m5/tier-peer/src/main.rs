use engine_core::{Edit, Workbook};
use engine_store::SqliteStore;
use serde_json::{json, Value};
use std::{
    io::{self, BufRead},
    path::Path,
};

fn run(q: Value) -> Value {
    let mut book = if let Some(names) = q.get("names") {
        let names: Vec<(String, String)> = serde_json::from_value(names.clone()).unwrap();
        match Workbook::with_schema(&[(1, "Sheet1".into())], &names) {
            Ok(book) => book,
            Err(e) => return json!({"schema_error":e}),
        }
    } else {
        Workbook::new().unwrap()
    };
    let mut diffs = Vec::new();
    let mut deltas = Vec::new();
    let mut store = q["db"]
        .as_str()
        .map(|p| SqliteStore::open(Path::new(p)).unwrap());
    if q["load"] == true {
        for row in store.as_ref().unwrap().load().unwrap() {
            let (diff, delta) = book
                .apply_batch(row.ops.clone(), row.clock_ms, row.seed)
                .unwrap();
            assert_eq!(delta, row);
            diffs.push(json!({"Ok":diff}));
            deltas.push(json!(delta));
        }
    }
    let mut direct = vec![];
    for b in q["batches"].as_array().unwrap() {
        if let Some(text) = b["direct"].as_str() {
            let result = book.set_user_input(0, 9, 5, text);
            if result.is_ok() {
                book.evaluate().unwrap();
            }
            direct.push(result);
        } else {
            let ops: Vec<Edit> = serde_json::from_value(b["ops"].clone()).unwrap();
            match book.apply_batch(
                ops,
                b["clock_ms"].as_i64().unwrap(),
                b["seed"].as_u64().unwrap(),
            ) {
                Ok((diff, delta)) => {
                    if let Some(s) = store.as_mut() {
                        s.append(&delta).unwrap();
                    }
                    deltas.push(json!(delta));
                    diffs.push(json!({"Ok":diff}));
                }
                Err(err) => diffs.push(json!({"Err":err})),
            }
        }
    }
    let sheets = book.sheet_catalog();
    let mut addresses = book.cell_addresses();
    addresses.sort_unstable();
    let mut raw = vec![];
    let cells = addresses
        .into_iter()
        .map(|(s, r, c)| {
            let i = sheets.iter().position(|(id, _)| *id == s).unwrap() as u32;
            raw.push(json!([s, r, c, book.cell_input(s, r, c).unwrap()]));
            json!({"sheet_id":s,"row":r,"col":c,"value":book.cell_value(i,r,c).unwrap()})
        })
        .collect::<Vec<_>>();
    json!({"sheets":sheets,"cells":cells,"raw":raw,"diffs":diffs,"deltas":deltas,"direct":direct})
}

fn main() {
    for line in io::stdin().lock().lines() {
        println!("{}", run(serde_json::from_str(&line.unwrap()).unwrap()));
    }
}
