use ironcalc_base::{cell::CellValue, mock_time, types::CellType, Model};
use proptest::test_runner::{Config, RngSeed, TestCaseError, TestRunner};
use serde_json::{json, Value};
use std::{
    env,
    io::{self, BufRead, Write},
};

include!(concat!(env!("OUT_DIR"), "/catalog.rs"));

#[path = "../../../register.rs"]
mod register;

fn oracle(q: Value) -> Value {
    let mut m = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    if let Some(names) = q["names"].as_array() {
        for name in names {
            m.new_defined_name(ironcalc_base::DefinedNameEntry::new(
                name[0].as_str().unwrap(),
                name[1].as_str().unwrap(),
            ))
            .unwrap();
        }
    }
    let mut ids = vec![1_u32];
    let mut rule = register::Cancellation::default();
    for b in q["batches"].as_array().unwrap() {
        mock_time::set_mock_time(b["clock_ms"].as_i64().unwrap());
        for op in b["ops"].as_array().unwrap() {
            let id = op["sheet_id"].as_u64().unwrap() as u32;
            if op["op"] == "add_sheet" {
                m.insert_sheet(op["name"].as_str().unwrap(), ids.len() as u32, Some(id))
                    .unwrap();
                ids.push(id);
            } else {
                let i = ids.iter().position(|p| *p == id).unwrap() as u32;
                let input = op["input"].as_str().unwrap();
                rule.set_input(
                    &mut m,
                    i,
                    op["row"].as_i64().unwrap() as i32,
                    op["col"].as_i64().unwrap() as i32,
                    input,
                )
                .unwrap();
            }
        }
        rule.evaluate(&mut m);
    }
    let mut addrs = m
        .get_all_cells()
        .into_iter()
        .map(|p| (ids[p.index as usize], p.index, p.row, p.column))
        .collect::<Vec<_>>();
    addrs.sort_unstable();
    let cells = addrs
        .into_iter()
        .map(|(id, i, r, c)| {
            let value = match (
                m.get_cell_type(i, r, c).unwrap(),
                m.get_cell_value_by_index(i, r, c).unwrap(),
            ) {
                (CellType::Number, CellValue::None) => json!(["blank"]),
                (CellType::Number, CellValue::Number(n)) => {
                    json!(["number", format!("{:016x}", n.to_bits())])
                }
                (CellType::Text, CellValue::String(s)) => json!(["text", s]),
                (CellType::ErrorValue, CellValue::String(s)) => json!(["error", s]),
                (CellType::LogicalValue, CellValue::Boolean(v)) => json!(["boolean", v]),
                bad => panic!("unexpected upstream value {bad:?}"),
            };
            json!({"sheet_id":id,"row":r,"col":c,"value":value})
        })
        .collect::<Vec<_>>();
    let sheets = m
        .get_worksheets_properties()
        .into_iter()
        .map(|s| (s.sheet_id, s.name))
        .collect::<Vec<_>>();
    json!({"sheets":sheets,"cells":cells})
}

fn main() {
    let args = env::args().collect::<Vec<_>>();
    match args[1].as_str() {
        "catalog" => println!("{}", catalog()),
        "oracle" => {
            for line in io::stdin().lock().lines() {
                println!("{}", oracle(serde_json::from_str(&line.unwrap()).unwrap()));
            }
        }
        "campaign" => {
            let cases: u32 = args[2].parse().unwrap();
            let seed: u64 = args[3].parse().unwrap();
            for tier in 0..4 {
                let mut runner = TestRunner::new(Config {
                    cases,
                    rng_seed: RngSeed::Fixed(seed ^ tier),
                    failure_persistence: None,
                    ..Config::default()
                });
                runner
                    .run(
                        &(0..497_usize, -500_i32..500, 1..17_i32, 0..6_u8, 1..96_u32),
                        |(index, x, y, shape, offset)| {
                            println!("{}", json!([tier, index, x, y, shape, offset]));
                            io::stdout().flush().unwrap();
                            let mut response = String::new();
                            io::stdin().read_line(&mut response).unwrap();
                            match response.trim_end() {
                                "ok" => Ok(()),
                                "" => panic!("campaign peer closed"),
                                err => Err(TestCaseError::fail(err.to_owned())),
                            }
                        },
                    )
                    .unwrap();
            }
        }
        _ => panic!("expected catalog, oracle or campaign"),
    }
}
