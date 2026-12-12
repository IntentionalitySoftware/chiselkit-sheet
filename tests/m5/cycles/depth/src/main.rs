use engine_base::{cell::CellValue, host_entropy, types::CellType, Model};
use serde_json::{json, Value};
use std::io;

fn snapshot(writes: &[(i32, i32, String)], depth: Option<usize>, stack: Option<usize>) -> Value {
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    if let Some(limit) = depth {
        model.set_max_evaluation_depth(limit);
    }
    if let Some(bytes) = stack {
        model.set_max_evaluation_stack(bytes);
    }
    for (row, col, raw) in writes {
        model.set_user_input(0, *row, *col, raw.clone()).unwrap();
    }
    host_entropy::install_key(29, 1, &[1]);
    model.evaluate();
    host_entropy::remove_key();
    let cells: Vec<_> = model
        .get_all_cells()
        .iter()
        .map(|p| {
            let value = match (
                model.get_cell_type(0, p.row, p.column).unwrap(),
                model.get_cell_value_by_index(0, p.row, p.column).unwrap(),
            ) {
                (CellType::Number, CellValue::Number(n)) => {
                    json!(["number", format!("{:016x}", n.to_bits())])
                }
                (CellType::ErrorValue, CellValue::String(e)) => json!(["error", e]),
                other => panic!("unexpected depth-sweep cell: {other:?}"),
            };
            json!([1, p.row, p.column, value])
        })
        .collect();
    json!(cells)
}

fn main() {
    let writes: Vec<(i32, i32, String)> = serde_json::from_reader(io::stdin()).unwrap();
    for mib in [4, 16] {
        std::thread::scope(|scope| {
            std::thread::Builder::new()
                .stack_size(mib << 20)
                .spawn_scoped(scope, || {
                    let unlimited = Some(usize::MAX);
                    for (depth, stack) in [
                        (None, None),
                        (Some(1), unlimited),
                        (Some(2), unlimited),
                        (Some(5), unlimited),
                        (Some(64), unlimited),
                        (unlimited, Some(1)),
                        (unlimited, Some(32768)),
                        (unlimited, Some(256 << 10)),
                        (unlimited, unlimited),
                    ] {
                        let cells = snapshot(&writes, depth, stack);
                        println!("{}", json!([mib, depth, stack, cells]));
                    }
                })
                .unwrap()
                .join()
                .unwrap()
        });
    }
}
