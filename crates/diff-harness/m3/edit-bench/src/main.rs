use engine_core::{Edit, Workbook};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::time::Instant;

#[derive(Deserialize)]
struct Fixture {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    cells: Vec<(u32, i32, i32, String)>,
}

fn main() {
    let f: Fixture = serde_json::from_reader(std::io::stdin().lock()).unwrap();
    #[cfg(feature = "named-schema")]
    let (mut book, mut ops) = (Workbook::with_schema(&f.sheets, &f.names).unwrap(), vec![]);
    #[cfg(not(feature = "named-schema"))]
    let (mut book, mut ops) = {
        assert!(f.names.is_empty());
        let ops: Vec<_> = f
            .sheets
            .into_iter()
            .skip(1)
            .map(|(sheet_id, name)| Edit::AddSheet { sheet_id, name })
            .collect();
        (Workbook::new().unwrap(), ops)
    };
    ops.extend(
        f.cells
            .into_iter()
            .map(|(sheet_id, row, col, input)| Edit::Set {
                sheet_id,
                row,
                col,
                input,
            }),
    );
    book.apply_batch(ops, 0, 1).unwrap();
    let mut elapsed = vec![];
    let mut hash = Sha256::new();
    for i in 0..110 {
        let edit = vec![Edit::Set {
            sheet_id: 3,
            row: 4 + (i * 97 % 1000),
            col: 2,
            input: (1_000_000 + i).to_string(),
        }];
        let start = Instant::now();
        let (diff, _) = book.apply_batch(edit, 0, 1).unwrap();
        let ns = start.elapsed().as_nanos();
        assert!(!diff.recomputed_dependents.is_empty());
        hash.update(serde_json::to_vec(&diff).unwrap());
        if i >= 10 {
            elapsed.push(ns);
        }
    }
    elapsed.sort();
    println!(
        "dcf n={} p50={:.3}ms p95={:.3}ms diff_sha256={:x}",
        elapsed.len(),
        elapsed[49] as f64 / 1e6,
        elapsed[94] as f64 / 1e6,
        hash.finalize()
    );
}
