use crate::{Cell, Value, Workbook};
use ironcalc_base::{cell::CellValue, types::CellType, Model};

pub struct Oracle(Model<'static>);

#[cfg(test)]
impl Oracle {
    /// Pristine IronCalc without the register cut, for the controls that need the raw answer.
    pub(crate) fn write_uncut(&mut self, p: Cell, input: &str) -> Result<(), String> {
        self.0
            .set_user_input(p.sheet, p.row, p.column, input.into())
    }
}

impl Workbook for Oracle {
    fn empty() -> Result<Self, String> {
        Model::new_empty("Book1", "en", "UTC", "en").map(Self)
    }

    fn add_sheet(&mut self, name: &str) -> Result<(), String> {
        self.0.add_sheet(name)
    }

    fn write(&mut self, p: Cell, input: &str) -> Result<(), String> {
        let input = crate::register::oracle_input(input).unwrap_or(input);
        self.0
            .set_user_input(p.sheet, p.row, p.column, input.into())
    }

    fn evaluate(&mut self) -> Result<(), String> {
        self.0.evaluate();
        Ok(())
    }

    fn read(&self, p: Cell) -> Result<Value, String> {
        let kind = self.0.get_cell_type(p.sheet, p.row, p.column)?;
        let raw = self.0.get_cell_value_by_index(p.sheet, p.row, p.column)?;
        match (kind, raw) {
            (CellType::Number, CellValue::None) => Ok(Value::Blank),
            (CellType::Number, CellValue::Number(n)) => Ok(Value::Number(n.to_bits())),
            (CellType::LogicalValue, CellValue::Boolean(v)) => Ok(Value::Boolean(v)),
            (CellType::Text, CellValue::String(s)) => Ok(Value::Text(s)),
            (CellType::ErrorValue, CellValue::String(s)) => Ok(Value::Error(s)),
            (kind, raw) => Err(format!(
                "inconsistent oracle value at {p}: {kind:?} {raw:?}"
            )),
        }
    }
}
