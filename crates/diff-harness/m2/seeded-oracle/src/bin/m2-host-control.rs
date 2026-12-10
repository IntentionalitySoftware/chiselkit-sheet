#[path = "../../../host-fixture.rs"]
mod fixture;

use ironcalc_base::{cell::CellValue, mock_time, Model};
use serde_json::{json, Value};

fn host((clock, seed): (i64, u64)) {
    mock_time::set_mock_time(clock);
    rand::reset(seed);
}

fn book() -> Model<'static> {
    Model::new_empty("Book1", "en", "UTC", "en").unwrap()
}

fn formulas(model: &mut Model) {
    for (col, formula) in fixture::FORMULAS.iter().enumerate() {
        model
            .set_user_input(0, 1, col as i32 + 1, formula.to_string())
            .unwrap();
    }
}

fn bits(model: &Model) -> Vec<String> {
    (1..=3)
        .map(
            |col| match model.get_cell_value_by_index(0, 1, col).unwrap() {
                CellValue::Number(n) => format!("{:016x}", n.to_bits()),
                other => panic!("expected a number: {other:?}"),
            },
        )
        .collect()
}

fn control(lane: usize) -> Value {
    host(fixture::ambient(lane));
    let mut observer = book();
    formulas(&mut observer);
    let mut ambient: Vec<_> = (0..5)
        .map(|_| {
            observer.evaluate();
            bits(&observer)
        })
        .collect();
    let mut other = book();
    formulas(&mut other);
    other.set_user_input(0, 1, 3, "=RAND()+0".into()).unwrap();
    other.evaluate();
    ambient.push(bits(&other));
    observer.evaluate();
    ambient.push(bits(&observer));

    let mut writer = book();
    let mut batches = Vec::new();
    for step in 0..3 {
        host(fixture::batch(lane, step));
        if step == 0 {
            formulas(&mut writer);
        } else if step == 1 {
            writer.insert_sheet("Spare", 1, Some(77)).unwrap();
        }
        writer.evaluate();
        batches.push(bits(&writer));
    }
    assert!(writer.set_user_input(0, 0, 1, "9".into()).is_err());
    json!({"ambient": ambient, "batches": batches})
}

fn main() {
    println!("{}", json!([control(0), control(1)]));
}
