#[path = "../../host-fixture.rs"]
mod fixture;

use engine_base::{host_entropy, mock_time};
use engine_core::{CellValue, Edit, Workbook};
use serde_json::{json, Value};
use std::sync::Barrier;
use std::thread;

fn set(row: i32, col: i32, input: &str) -> Edit {
    Edit::Set {
        sheet_id: 1,
        row,
        col,
        input: input.into(),
    }
}

fn bits(book: &Workbook) -> Vec<String> {
    (1..=3)
        .map(|col| match book.cell_value(0, 1, col).unwrap() {
            CellValue::Number(n) => format!("{:016x}", n.to_bits()),
            other => panic!("expected a number: {other:?}"),
        })
        .collect()
}

fn observe(book: &mut Workbook) -> Vec<String> {
    book.evaluate().unwrap();
    bits(book)
}

fn lane(lane: usize, ready: &Barrier) -> Value {
    let (clock, seed) = fixture::ambient(lane);
    mock_time::set_mock_time(clock);
    host_entropy::reset(seed);
    ready.wait();
    let mut observer = Workbook::new().unwrap();
    let mut writer = Workbook::new().unwrap();
    for (i, formula) in fixture::FORMULAS.iter().enumerate() {
        observer
            .set_user_input(0, 1, i as i32 + 1, formula)
            .unwrap();
    }
    let mut ambient = vec![observe(&mut observer)];
    let mut batches = Vec::new();
    for step in 0..3 {
        let ops = match step {
            0 => fixture::FORMULAS
                .iter()
                .enumerate()
                .map(|(i, formula)| set(1, i as i32 + 1, formula))
                .collect(),
            1 => vec![Edit::AddSheet {
                sheet_id: 77,
                name: "Spare".into(),
            }],
            _ => vec![],
        };
        let (clock, seed) = fixture::batch(lane, step);
        let (diff, delta) = writer.apply_batch(ops, clock, seed).unwrap();
        assert_eq!(
            (diff.tx_id, delta.tx_id),
            (step as u64 + 1, step as u64 + 1)
        );
        batches.push(bits(&writer));
        ambient.push(observe(&mut observer));
        if step == 0 {
            let rejected = vec![
                set(1, 3, "=0"),
                Edit::AddSheet {
                    sheet_id: 77,
                    name: "Spare".into(),
                },
                set(0, 1, "9"),
            ];
            assert!(writer.apply_batch(rejected, i64::MIN, 1).is_err());
            assert_eq!(bits(&writer), batches[step]);
            assert_eq!(writer.sheet_catalog(), [(1, String::from("Sheet1"))]);
            assert_eq!(
                writer.cell_input(1, 1, 3).unwrap().as_deref(),
                Some("=RAND()")
            );
            ambient.push(observe(&mut observer));
        }
    }
    let mut fresh = Workbook::new().unwrap();
    assert_eq!(fresh.apply_batch(vec![], i64::MAX, 0).unwrap().0.tx_id, 1);
    writer.set_user_input(0, 1, 3, "=RAND()+0").unwrap();
    ambient.push(observe(&mut writer));
    ambient.push(observe(&mut observer));
    assert!(Workbook::new().is_ok());
    json!({"ambient": ambient, "batches": batches})
}

fn main() {
    let ready = Barrier::new(2);
    let result = thread::scope(|scope| {
        let ready = &ready;
        let lanes: Vec<_> = (0..2)
            .map(|i| scope.spawn(move || lane(i, ready)))
            .collect();
        lanes
            .into_iter()
            .map(|t| t.join().unwrap())
            .collect::<Vec<_>>()
    });
    println!("{}", json!(result));
}
