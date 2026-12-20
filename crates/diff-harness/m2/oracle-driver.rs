#[path = "wire.rs"]
mod wire;
#[path = "../register.rs"]
mod register;

use ironcalc_base::{cell::CellValue, mock_time, types::CellType, Model};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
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

/// How an oracle book is evaluated. Pristine keeps the anchor order its earlier evaluations arrived
/// at (`Live`, the referee's book as before). Decision A (David Turner, 2026-12-20;
/// docs/contracts/m13.md §4.1) starts every evaluation from the natural order, as a cold open does:
/// the second book is rebuilt from its own workbook before each one (`Canonical`). Where the two
/// differ the record carries the canonical state and the departure's class; tests/m2/gate.py grades
/// against it only for a registered class.
#[derive(Clone, Copy, PartialEq)]
enum Order {
    Canonical,
    Live,
}

fn apply(
    model: &mut Model<'static>,
    rule: &mut register::Cancellation,
    req: &Request,
    order: Order,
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
    if order == Order::Canonical {
        *model = Model::from_workbook(model.workbook.clone(), "en")?;
    }
    rule.evaluate_with(model, entropy_state, reset_entropy);
    Ok(())
}

/// The accepted batches replayed on a fresh book, with every random draw the same value when
/// `frozen` (so draw positions cannot matter).
fn replayed(committed: &[Request], order: Order, frozen: bool) -> Model<'static> {
    let mut model = book();
    let mut rule = register::Cancellation::default();
    freeze_entropy(frozen);
    for req in committed {
        apply(&mut model, &mut rule, req, order).unwrap();
    }
    freeze_entropy(false);
    model
}

/// One book's state over the addresses the referee reads, and its formula cells.
fn observe(model: &Model, raw: &BTreeMap<Addr, String>, probes: &[Addr]) -> (Value, Vec<Addr>) {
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
        (raw.get(&p).cloned(), read(model, i, p.1, p.2))
    });
    (state, formulas)
}

/// The class of a departure of pristine's live order from the canonical one (tests/m13/deviations.toml).
/// The anchor order is the only state a pristine book carries from one evaluation to the next, so
/// every departure comes from it:
/// * `draw-position`: the two books agree once every random draw is the same value;
/// * `collision-winner`: they still differ, an array formula is #SPILL! or #CIRC! in exactly one book
///   (an anchor won or lost a contested cell), and the canonical book has no #CIRC! the live one lacks;
/// * `unclassified`: anything else, for example a #CIRC! only the canonical order produces.
fn classify(committed: &[Request], raw: &BTreeMap<Addr, String>, probes: &[Addr]) -> &'static str {
    let canonical = observe(&replayed(committed, Order::Canonical, true), raw, probes).0;
    let live = observe(&replayed(committed, Order::Live, true), raw, probes).0;
    if canonical == live {
        return "draw-position";
    }
    let error = |state: &Value, codes: &[&str]| -> BTreeSet<String> {
        state["cells"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|c| c[3].as_str().is_some_and(|raw| raw.starts_with('=')))
            .filter(|c| c[4][0] == "error" && codes.iter().any(|code| c[4][1] == *code))
            .map(|c| format!("{},{},{}", c[0], c[1], c[2]))
            .collect()
    };
    let lost = ["#SPILL!", "#CIRC!"];
    let (a, b) = (error(&canonical, &lost), error(&live, &lost));
    let new_circ = error(&canonical, &["#CIRC!"])
        .difference(&error(&live, &["#CIRC!"]))
        .next()
        .is_some();
    if a != b && !new_circ {
        "collision-winner"
    } else {
        "unclassified"
    }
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
    let mut canonical = book();
    let mut canonical_rule = register::Cancellation::default();
    let mut committed = Vec::new();
    let mut raw = BTreeMap::<Addr, String>::new();
    let (probes, records) = wire::stream();
    for record in records {
        let req: Request = serde_json::from_value(record).unwrap();
        if req.reject {
            let mut tentative = book();
            let mut tentative_rule = register::Cancellation::default();
            for accepted in &committed {
                apply(&mut tentative, &mut tentative_rule, accepted, Order::Live).unwrap();
            }
            assert!(
                apply(&mut tentative, &mut tentative_rule, &req, Order::Live).is_err(),
                "invalid fixture was accepted by oracle"
            );
        } else {
            apply(&mut model, &mut rule, &req, Order::Live).unwrap();
            apply(&mut canonical, &mut canonical_rule, &req, Order::Canonical).unwrap();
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
        let (state, formulas) = observe(&model, &raw, &probes);
        let other = observe(&canonical, &raw, &probes).0;
        if other != state {
            let departure = classify(&committed, &raw, &probes);
            println!("{}", json!({"state":state, "formulas":formulas, "departure": departure, "canonical": other}));
            continue;
        }
        println!("{}", json!({"state":state, "formulas":formulas}));
    }
}
