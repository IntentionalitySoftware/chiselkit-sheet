#[path = "wire.rs"]
mod wire;
#[path = "../register.rs"]
mod register;

use ironcalc_base::{cell::CellValue, mock_time, types::CellType, Model};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use wire::{Addr, Request};

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum Op {
    AddSheet {
        sheet_id: u32,
        name: String,
    },
    Set {
        sheet_id: u32,
        row: i32,
        col: i32,
        input: String,
    },
}

fn book() -> Model<'static> {
    Model::new_empty("Book1", "en", "UTC", "en").unwrap()
}

fn apply(
    model: &mut Model,
    rule: &mut register::Cancellation,
    req: &Request,
) -> Result<(), String> {
    if req.seed > i64::MAX as u64 {
        return Err("seed outside protocol range".into());
    }
    mock_time::set_mock_time(req.clock_ms);
    reset_entropy(req.seed);
    let ops: Vec<Op> = serde_json::from_value(req.ops.clone()).unwrap();
    let mut ids: Vec<_> = model
        .get_worksheets_properties()
        .iter()
        .map(|s| s.sheet_id)
        .collect();
    for op in ops {
        match op {
            Op::AddSheet { sheet_id, name } => {
                if sheet_id == 0 || ids.contains(&sheet_id) {
                    return Err("invalid sheet id".into());
                }
                model.insert_sheet(&name, ids.len() as u32, Some(sheet_id))?;
                ids.push(sheet_id);
            }
            Op::Set {
                sheet_id,
                row,
                col,
                input,
            } => {
                let i = ids
                    .iter()
                    .position(|&id| id == sheet_id)
                    .ok_or("unknown sheet")?;
                rule.set_input(model, i as u32, row, col, &input)?;
            }
        }
    }
    rule.evaluate_with(model, entropy_state, reset_entropy);
    Ok(())
}

fn read(model: &Model, index: u32, r: i32, c: i32) -> Value {
    match (
        model.get_cell_type(index, r, c).unwrap(),
        model.get_cell_value_by_index(index, r, c).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => json!(["blank"]),
        (CellType::Number, CellValue::Number(n)) => {
            json!(["number", format!("{:016x}", n.to_bits())])
        }
        (CellType::Text, CellValue::String(s)) => json!(["text", s]),
        (CellType::ErrorValue, CellValue::String(e)) => json!(["error", e]),
        (CellType::LogicalValue, CellValue::Boolean(b)) => json!(["boolean", b]),
        bad => panic!("inconsistent oracle read {bad:?}"),
    }
}

fn main() {
    let mut model = book();
    let mut rule = register::Cancellation::default();
    let mut committed = Vec::new();
    let mut raw = BTreeMap::<Addr, String>::new();
    let (probes, records) = wire::stream();
    for record in records {
        let req: Request = serde_json::from_value(record).unwrap();
        if req.reject {
            let mut tentative = book();
            let mut tentative_rule = register::Cancellation::default();
            for accepted in &committed {
                apply(&mut tentative, &mut tentative_rule, accepted).unwrap();
            }
            assert!(
                apply(&mut tentative, &mut tentative_rule, &req).is_err(),
                "invalid fixture was accepted by oracle"
            );
        } else {
            apply(&mut model, &mut rule, &req).unwrap();
            let ops: Vec<Op> = serde_json::from_value(req.ops.clone()).unwrap();
            for op in ops {
                if let Op::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } = op
                {
                    if input.is_empty() {
                        raw.remove(&(sheet_id, row, col));
                    } else {
                        raw.insert((sheet_id, row, col), input);
                    }
                }
            }
            committed.push(req);
        }
        let sheets: Vec<_> = model
            .get_worksheets_properties()
            .into_iter()
            .map(|s| (s.sheet_id, s.name))
            .collect();
        let mut cells: Vec<_> = model
            .get_all_cells()
            .into_iter()
            .map(|p| (sheets[p.index as usize].0, p.row, p.column))
            .collect();
        cells.extend(raw.keys().copied());
        cells.extend(probes.iter().copied());
        let mut formulas = Vec::new();
        let state = wire::snapshot(sheets, cells, |p, i| {
            if model.get_cell_formula(i, p.1, p.2).unwrap().is_some() {
                formulas.push(p);
            }
            (raw.get(&p).cloned(), read(&model, i, p.1, p.2))
        });
        println!("{}", json!({"state":state, "formulas":formulas}));
    }
}
