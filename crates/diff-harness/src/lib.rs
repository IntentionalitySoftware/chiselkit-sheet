//! M1's native differential gate. Both gates run exactly the same scenarios.

mod cases;
mod oracle;
mod surface;

use proptest::test_runner::{Config, RngSeed, TestCaseError, TestRunner};
use std::{
    fmt,
    hash::{BuildHasher, RandomState},
};

pub use oracle::Oracle;
pub use surface::check_surface;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Cell {
    pub sheet: u32,
    pub row: i32,
    pub column: i32,
}

impl Cell {
    fn new(sheet: u32, row: i32, column: i32) -> Self {
        Self { sheet, row, column }
    }
}

impl fmt::Display for Cell {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "Sheet{}!R{}C{}",
            u64::from(self.sheet) + 1,
            self.row,
            self.column
        )
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Value {
    Blank,
    Number(u64),
    Text(String),
    Boolean(bool),
    Error(String),
}

pub trait Workbook: Sized {
    fn empty() -> Result<Self, String>;
    fn add_sheet(&mut self, name: &str) -> Result<(), String>;
    fn write(&mut self, cell: Cell, input: &str) -> Result<(), String>;
    fn evaluate(&mut self) -> Result<(), String>;
    fn read(&self, cell: Cell) -> Result<Value, String>;
}

#[derive(Debug, Default)]
struct Batch {
    edits: Vec<(Cell, String)>,
    witnesses: Vec<(Cell, Value)>,
}

#[derive(Debug)]
struct Case {
    name: &'static str,
    sheets: u32,
    rows: i32,
    columns: i32,
    batches: Vec<Batch>,
}

impl Case {
    fn cells(&self) -> impl Iterator<Item = Cell> + '_ {
        (0..self.sheets).flat_map(move |sheet| {
            (1..=self.rows).flat_map(move |row| {
                (1..=self.columns).map(move |column| Cell::new(sheet, row, column))
            })
        })
    }
}

// A complete, validated oracle transcript must exist before the candidate is constructed.
fn visit<W: Workbook>(
    case: &Case,
    mut check: impl FnMut(usize, &W) -> Result<(), String>,
) -> Result<(), String> {
    let mut book = W::empty()?;
    for sheet in 2..=case.sheets {
        book.add_sheet(&format!("Sheet{sheet}"))?;
    }
    for (i, batch) in case.batches.iter().enumerate() {
        for (cell, input) in &batch.edits {
            book.write(*cell, input)
                .map_err(|e| format!("batch {i} write {cell} {input:?}: {e}"))?;
        }
        book.evaluate()
            .map_err(|e| format!("batch {i} evaluate: {e}"))?;
        check(i, &book)?;
    }
    Ok(())
}

fn compare<W: Workbook>(case: &Case) -> Result<(), String> {
    let mut snapshots = Vec::with_capacity(case.batches.len());
    visit::<Oracle>(case, |i, book| {
        for (cell, expected) in &case.batches[i].witnesses {
            let actual = book.read(*cell)?;
            if actual != *expected {
                return Err(format!(
                    "batch {i} witness {cell}: expected {expected:?}, got {actual:?}"
                ));
            }
        }
        snapshots.push(
            case.cells()
                .map(|p| book.read(p))
                .collect::<Result<Vec<_>, _>>()?,
        );
        Ok(())
    })
    .map_err(|e| format!("oracle {}: {e}", case.name))?;

    visit::<W>(case, |i, book| {
        for (cell, expected) in case.cells().zip(&snapshots[i]) {
            let actual = book
                .read(cell)
                .map_err(|e| format!("batch {i} read {cell}: {e}"))?;
            if actual != *expected {
                return Err(format!(
                    "batch {i} {cell}: expected {expected:?}, got {actual:?}"
                ));
            }
        }
        Ok(())
    })
    .map_err(|e| format!("candidate {}: {e}", case.name))
}

/// Every fixed case must meet its oracle witnesses as well as full differential equality.
pub fn check_regressions<W: Workbook>() {
    for case in cases::fixed_cases() {
        compare::<W>(&case).unwrap_or_else(|e| panic!("{e}"));
    }
}

/// `PROPTEST_CASES` sets a positive case count, `PROPTEST_RNG_SEED` replays a run.
fn check_strategy<W: Workbook>(strategy: impl proptest::strategy::Strategy<Value = Case>) {
    let cases = match std::env::var("PROPTEST_CASES") {
        Ok(s) => s
            .parse::<u32>()
            .ok()
            .filter(|n| *n > 0)
            .expect("PROPTEST_CASES must be a positive u32"),
        Err(std::env::VarError::NotPresent) => 64,
        Err(err) => panic!("invalid PROPTEST_CASES: {err}"),
    };
    let seed = match std::env::var("PROPTEST_RNG_SEED") {
        Ok(s) => s.parse::<u64>().expect("PROPTEST_RNG_SEED must be a u64"),
        Err(std::env::VarError::NotPresent) => RandomState::new().hash_one("m1"),
        Err(err) => panic!("invalid PROPTEST_RNG_SEED: {err}"),
    };
    let mut runner = TestRunner::new(Config {
        cases,
        rng_seed: RngSeed::Fixed(seed),
        failure_persistence: None,
        ..Config::default()
    });
    runner
        .run(&strategy, |case| {
            compare::<W>(&case).map_err(TestCaseError::fail)
        })
        .unwrap_or_else(|e| panic!("PROPTEST_CASES={cases} PROPTEST_RNG_SEED={seed}\n{e}"));
}

pub fn check_generated<W: Workbook>() {
    check_strategy::<W>(cases::graphs());
}

pub fn check_spill_rewrites<W: Workbook>() {
    check_strategy::<W>(cases::spill_rewrites());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn oracle_regressions() {
        check_regressions::<Oracle>();
    }

    #[test]
    fn oracle_generated() {
        check_generated::<Oracle>();
    }

    #[test]
    fn oracle_spill_rewrites() {
        check_spill_rewrites::<Oracle>();
    }

    #[test]
    fn oracle_api_surface() {
        check_surface::<Oracle>();
    }

    #[test]
    fn comparator_rejects_one_bit_wrong_inside_a_spill() {
        struct Perturbed(Oracle);
        impl Workbook for Perturbed {
            fn empty() -> Result<Self, String> {
                Oracle::empty().map(Self)
            }
            fn add_sheet(&mut self, name: &str) -> Result<(), String> {
                self.0.add_sheet(name)
            }
            fn write(&mut self, cell: Cell, input: &str) -> Result<(), String> {
                self.0.write(cell, input)
            }
            fn evaluate(&mut self) -> Result<(), String> {
                self.0.evaluate()
            }
            fn read(&self, cell: Cell) -> Result<Value, String> {
                let value = self.0.read(cell)?;
                if cell == Cell::new(0, 2, 2) {
                    if let Value::Number(bits) = value {
                        return Ok(Value::Number(bits ^ 1));
                    }
                }
                Ok(value)
            }
        }
        let error = compare::<Perturbed>(&cases::spill_case()).unwrap_err();
        assert!(
            error.contains("candidate spills: batch 1 Sheet1!R2C2: expected Number("),
            "{error}"
        );
    }
}
