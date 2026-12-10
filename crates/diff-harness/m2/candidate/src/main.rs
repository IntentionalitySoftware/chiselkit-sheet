#[path = "../../wire.rs"]
mod wire;

use engine_core::{CellChange, CellValue, Edit, MutationDiff, RowDelta, Workbook};
use serde_json::json;

fn serialize(diff: &MutationDiff) -> String {
    let _: u64 = diff.tx_id;
    let _: &Vec<CellChange> = &diff.changed_inputs;
    let _: &Vec<CellChange> = &diff.recomputed_dependents;
    serde_json::to_string(diff).unwrap()
}

fn main() {
    let mut book = Workbook::new().unwrap();
    let (probes, records) = wire::stream();
    for record in records {
        if record.is_null() {
            book = Workbook::new().expect("create an independent workbook on the same thread");
            continue;
        }
        let req: wire::Request = serde_json::from_value(record).unwrap();
        let ops: Vec<Edit> = serde_json::from_value(req.ops).unwrap();
        let result: Result<(MutationDiff, RowDelta), String> =
            book.apply_batch(ops, req.clock_ms, req.seed);
        let (diff, delta) = match result {
            Ok((diff, delta)) => (Some(serialize(&diff)), Some(delta)),
            Err(_) if req.reject => (None, None),
            Err(e) => panic!("valid batch rejected: {e}"),
        };
        let mut cells = book.cell_addresses();
        cells.extend(probes.iter().copied());
        let state = wire::snapshot(book.sheet_catalog(), cells, |p, i| {
            let value = match book.cell_value(i, p.1, p.2).unwrap() {
                CellValue::Blank => json!(["blank"]),
                CellValue::Number(n) => json!(["number", format!("{:016x}", n.to_bits())]),
                CellValue::Text(s) => json!(["text", s]),
                CellValue::Boolean(b) => json!(["boolean", b]),
                CellValue::Error(e) => json!(["error", e]),
            };
            (book.cell_input(p.0, p.1, p.2).unwrap(), value)
        });
        println!("{}", json!({"state":state, "diff":diff, "delta":delta}));
    }
}
