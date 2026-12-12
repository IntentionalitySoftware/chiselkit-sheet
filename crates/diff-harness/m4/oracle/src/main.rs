#[path = "../../../register.rs"]
mod register;

use ironcalc_base::{cell::CellValue, mock_time, types::CellType, DefinedNameEntry, Model};
use serde::{Deserialize, Serialize, Serializer};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, Write};

type Addr = (u32, i32, i32);
type Edit = (u32, i32, i32, String);

#[derive(Deserialize)]
struct Scenario {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    cells: Vec<Edit>,
    batches: Vec<Vec<Edit>>,
}

#[derive(Clone, PartialEq)]
enum Typed {
    Blank,
    Number(u64),
    Text(String),
    Boolean(bool),
    Error(String),
}

impl Serialize for Typed {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        match self {
            Self::Blank => ["blank"].serialize(s),
            Self::Number(bits) => ("number", format!("{bits:016x}")).serialize(s),
            Self::Text(value) => ("text", value).serialize(s),
            Self::Boolean(value) => ("boolean", value).serialize(s),
            Self::Error(value) => ("error", value).serialize(s),
        }
    }
}

fn read(book: &Model, index: u32, row: i32, col: i32) -> Typed {
    match (
        book.get_cell_type(index, row, col).unwrap(),
        book.get_cell_value_by_index(index, row, col).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => Typed::Blank,
        (CellType::Number, CellValue::Number(n)) => Typed::Number(n.to_bits()),
        (CellType::Text, CellValue::String(s)) => Typed::Text(s),
        (CellType::LogicalValue, CellValue::Boolean(b)) => Typed::Boolean(b),
        (CellType::ErrorValue, CellValue::String(e)) => Typed::Error(e),
        bad => panic!("inconsistent oracle read {bad:?}"),
    }
}

#[derive(Serialize)]
struct Snapshot {
    state: String,
    moved: Vec<(u32, i32, i32, Typed, Typed)>,
    errors: usize,
}

fn run(scenario: Scenario, mut out: impl Write) {
    mock_time::set_mock_time(1_700_000_000_000);
    let mut book = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    assert_eq!(scenario.sheets.first(), Some(&(1, "Sheet1".into())));
    let mut indexes = BTreeMap::new();
    for (i, (id, name)) in scenario.sheets.iter().enumerate() {
        if i != 0 {
            book.insert_sheet(name, i as u32, Some(*id)).unwrap();
        }
        assert!(indexes.insert(*id, i as u32).is_none());
    }
    for (name, formula) in &scenario.names {
        book.new_defined_name(DefinedNameEntry::new(name, formula))
            .unwrap();
    }

    let mut raw = BTreeMap::new();
    let mut previous = BTreeMap::<Addr, Typed>::new();
    let mut line = Vec::new();
    for (step, edits) in std::iter::once(scenario.cells)
        .chain(scenario.batches)
        .enumerate()
    {
        let mut direct = BTreeSet::new();
        for (id, row, col, input) in edits {
            let addr = (id, row, col);
            if step != 0 {
                direct.insert(addr);
            }
            book.set_user_input(
                indexes[&id],
                row,
                col,
                register::oracle_formula(&input).into_owned(),
            )
            .unwrap();
            if input.is_empty() {
                raw.remove(&addr);
            } else {
                raw.insert(addr, input);
            }
        }
        book.evaluate();
        let mut addresses = book
            .get_all_cells()
            .into_iter()
            .map(|p| (scenario.sheets[p.index as usize].0, p.row, p.column))
            .collect::<Vec<_>>();
        addresses.extend(raw.keys().copied());
        addresses.extend(previous.keys().copied());
        addresses.sort_unstable();
        addresses.dedup();

        let mut digest = Sha256::new();
        let mut moved = Vec::new();
        let mut errors = 0;
        for addr @ (id, row, col) in addresses {
            let value = read(&book, indexes[&id], row, col);
            if matches!(value, Typed::Error(_)) {
                errors += 1;
            }
            let input = raw.get(&addr);
            if input.is_some() || value != Typed::Blank {
                line.clear();
                serde_json::to_writer(&mut line, &(id, row, col, input, &value)).unwrap();
                line.push(b'\n');
                digest.update(&line);
            }
            let before = previous.get(&addr).unwrap_or(&Typed::Blank);
            if *before != value {
                if step != 0 && !direct.contains(&addr) {
                    moved.push((id, row, col, before.clone(), value.clone()));
                }
                if value == Typed::Blank {
                    previous.remove(&addr);
                } else {
                    previous.insert(addr, value);
                }
            }
        }
        let state = format!("{:x}", digest.finalize());
        serde_json::to_writer(
            &mut out,
            &Snapshot {
                state,
                moved,
                errors,
            },
        )
        .unwrap();
        out.write_all(b"\n").unwrap();
        out.flush().unwrap();
    }
}

fn main() {
    let scenario = serde_json::from_reader(io::stdin().lock()).unwrap();
    run(scenario, io::BufWriter::new(io::stdout().lock()));
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    #[test]
    fn state_and_moves_include_spills_and_use_stable_ids() {
        let scenario = json!({
            "sheets": [[1, "Sheet1"], [17, "Inputs"], [5, "Output"]],
            "names": [["Units", "Inputs!$A$1"]],
            "cells": [[5, 1, 1, "=SEQUENCE(Units)"], [17, 1, 1, "2"]],
            "batches": [
                [[17, 1, 1, "1"]],
                [[17, 1, 1, "2"], [17, 1, 1, "3"]],
                [[17, 1, 1, "3.0"]],
                [[5, 1, 1, ""], [17, 1, 1, ""]],
                [[1, 1, 1, "=1/0"], [1, 2, 1, "'#DIV/0!"]]
            ]
        });
        let mut buf = Vec::new();
        run(serde_json::from_value(scenario).unwrap(), &mut buf);
        let snapshots: Vec<Value> = serde_json::Deserializer::from_slice(&buf)
            .into_iter()
            .map(Result::unwrap)
            .collect();
        assert_eq!(snapshots.len(), 6);

        let initial = concat!(
            "[5,1,1,\"=SEQUENCE(Units)\",[\"number\",\"3ff0000000000000\"]]\n",
            "[5,2,1,null,[\"number\",\"4000000000000000\"]]\n",
            "[17,1,1,\"2\",[\"number\",\"4000000000000000\"]]\n"
        );
        assert_eq!(
            snapshots[0]["state"],
            format!("{:x}", Sha256::digest(initial))
        );
        let two = json!(["number", "4000000000000000"]);
        let three = json!(["number", "4008000000000000"]);
        let blank = json!(["blank"]);
        assert_eq!(snapshots[0]["moved"], json!([]));
        assert_eq!(snapshots[1]["moved"], json!([[5, 2, 1, two, blank]]));
        assert_eq!(
            snapshots[2]["moved"],
            json!([[5, 2, 1, blank, two], [5, 3, 1, blank, three]])
        );
        assert_eq!(snapshots[3]["moved"], json!([]));
        assert_ne!(snapshots[2]["state"], snapshots[3]["state"]);
        assert_eq!(
            snapshots[4]["moved"],
            json!([[5, 2, 1, two, blank], [5, 3, 1, three, blank]])
        );
        assert_eq!(snapshots[4]["state"], format!("{:x}", Sha256::digest([])));
        assert!(snapshots[..5].iter().all(|s| s["errors"] == 0));
        assert_eq!(snapshots[5]["errors"], 1);
    }
}
