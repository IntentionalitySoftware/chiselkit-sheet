use diff_harness::{Cell, Value, Workbook};
use engine_core::CellValue;

struct Engine(engine_core::Workbook);

impl Workbook for Engine {
    fn empty() -> Result<Self, String> {
        engine_core::Workbook::new().map(Self)
    }

    fn add_sheet(&mut self, name: &str) -> Result<(), String> {
        self.0.add_sheet(name)
    }

    fn write(&mut self, p: Cell, input: &str) -> Result<(), String> {
        self.0.set_user_input(p.sheet, p.row, p.column, input)
    }

    fn evaluate(&mut self) -> Result<(), String> {
        self.0.evaluate()
    }

    fn read(&self, p: Cell) -> Result<Value, String> {
        Ok(match self.0.cell_value(p.sheet, p.row, p.column)? {
            CellValue::Blank => Value::Blank,
            CellValue::Number(n) => Value::Number(n.to_bits()),
            CellValue::Text(s) => Value::Text(s),
            CellValue::Boolean(b) => Value::Boolean(b),
            CellValue::Error(code) => Value::Error(code),
        })
    }
}

#[test]
fn engine_regressions() {
    diff_harness::check_regressions::<Engine>();
}

#[test]
fn engine_generated() {
    diff_harness::check_generated::<Engine>();
}

#[test]
fn engine_spill_rewrites() {
    diff_harness::check_spill_rewrites::<Engine>();
}

#[test]
fn engine_api_surface() {
    diff_harness::check_surface::<Engine>();
}
