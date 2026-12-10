//! Typed, agent-facing workbook API over the `engine-base` fork of IronCalc.

use engine_base::{cell::CellValue as RawValue, types::CellType, Model};

const WORKBOOK_NAME: &str = "Book1";
const LOCALE: &str = "en";
const LANGUAGE: &str = "en";
const TIMEZONE: &str = "UTC";

/// The evaluated value of one cell.
#[derive(Debug, Clone, PartialEq)]
pub enum CellValue {
    Blank,
    Number(f64),
    Text(String),
    Boolean(bool),
    Error(String),
}

/// A workbook evaluated by IronCalc's own engine.
pub struct Workbook {
    model: Model<'static>,
}

impl Workbook {
    /// Creates an empty workbook with one sheet, `Sheet1`, in English, UTC and
    /// IronCalc's default date system.
    pub fn new() -> Result<Self, String> {
        let model = Model::new_empty(WORKBOOK_NAME, LOCALE, TIMEZONE, LANGUAGE)?;
        Ok(Self { model })
    }

    /// Appends a sheet named `name`.
    pub fn add_sheet(&mut self, name: &str) -> Result<(), String> {
        self.model.add_sheet(name)
    }

    /// Writes `input` to a cell as user input: a leading `=` makes a formula,
    /// a leading `'` forces text, and the empty string clears the cell.
    pub fn set_user_input(
        &mut self,
        sheet: u32,
        row: i32,
        column: i32,
        input: &str,
    ) -> Result<(), String> {
        self.model
            .set_user_input(sheet, row, column, input.to_string())
    }

    /// Recalculates every formula in the workbook.
    pub fn evaluate(&mut self) -> Result<(), String> {
        self.model.evaluate();
        Ok(())
    }

    /// Returns the evaluated value of a cell. Formula errors are values, not `Err`.
    pub fn cell_value(&self, sheet: u32, row: i32, column: i32) -> Result<CellValue, String> {
        let kind = self.model.get_cell_type(sheet, row, column)?;
        let raw = self.model.get_cell_value_by_index(sheet, row, column)?;
        match (kind, raw) {
            (CellType::Number, RawValue::None) => Ok(CellValue::Blank),
            (CellType::Number, RawValue::Number(n)) => Ok(CellValue::Number(n)),
            (CellType::LogicalValue, RawValue::Boolean(b)) => Ok(CellValue::Boolean(b)),
            (CellType::Text, RawValue::String(s)) => Ok(CellValue::Text(s)),
            (CellType::ErrorValue, RawValue::String(code)) => Ok(CellValue::Error(code)),
            (kind, raw) => Err(format!(
                "cell ({sheet}, {row}, {column}) has no evaluated value: {kind:?} {raw:?}"
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn value(wb: &Workbook, sheet: u32, row: i32, column: i32) -> CellValue {
        wb.cell_value(sheet, row, column).unwrap()
    }

    #[test]
    fn new_workbook_has_one_blank_sheet() {
        let wb = Workbook::new().unwrap();
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Blank);
        assert!(wb.cell_value(1, 1, 1).is_err());
    }

    #[test]
    fn typed_values() {
        let mut wb = Workbook::new().unwrap();
        wb.set_user_input(0, 1, 1, "2").unwrap();
        wb.set_user_input(0, 1, 2, "=A1*3").unwrap();
        wb.set_user_input(0, 1, 3, "hello").unwrap();
        wb.set_user_input(0, 1, 4, "TRUE").unwrap();
        wb.set_user_input(0, 1, 5, "=1/0").unwrap();
        wb.set_user_input(0, 1, 6, "'#DIV/0!").unwrap();
        wb.set_user_input(0, 1, 7, "'=A1").unwrap();
        wb.set_user_input(0, 1, 8, "=\"\"").unwrap();
        wb.set_user_input(0, 1, 9, "0").unwrap();
        wb.evaluate().unwrap();
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Number(2.0));
        assert_eq!(value(&wb, 0, 1, 2), CellValue::Number(6.0));
        assert_eq!(value(&wb, 0, 1, 3), CellValue::Text("hello".into()));
        assert_eq!(value(&wb, 0, 1, 4), CellValue::Boolean(true));
        assert_eq!(value(&wb, 0, 1, 5), CellValue::Error("#DIV/0!".into()));
        assert_eq!(value(&wb, 0, 1, 6), CellValue::Text("#DIV/0!".into()));
        assert_eq!(value(&wb, 0, 1, 7), CellValue::Text("=A1".into()));
        assert_eq!(value(&wb, 0, 1, 8), CellValue::Text(String::new()));
        assert_eq!(value(&wb, 0, 1, 9), CellValue::Number(0.0));
    }

    #[test]
    fn clear_cross_sheet_cycles_and_spills() {
        let mut wb = Workbook::new().unwrap();
        wb.add_sheet("Data").unwrap();
        wb.set_user_input(1, 1, 1, "5").unwrap();
        wb.set_user_input(0, 1, 1, "=Data!A1+1").unwrap();
        wb.set_user_input(0, 2, 1, "=A3").unwrap();
        wb.set_user_input(0, 3, 1, "=A2").unwrap();
        wb.set_user_input(0, 1, 3, "=SEQUENCE(3)").unwrap();
        wb.evaluate().unwrap();
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Number(6.0));
        assert_eq!(value(&wb, 0, 2, 1), CellValue::Error("#CIRC!".into()));
        assert_eq!(value(&wb, 0, 3, 3), CellValue::Number(3.0));

        wb.set_user_input(1, 1, 1, "").unwrap();
        wb.set_user_input(0, 3, 1, "7").unwrap();
        wb.set_user_input(0, 1, 3, "=SEQUENCE(2)").unwrap();
        wb.evaluate().unwrap();
        assert_eq!(value(&wb, 1, 1, 1), CellValue::Blank);
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Number(1.0));
        assert_eq!(value(&wb, 0, 2, 1), CellValue::Number(7.0));
        assert_eq!(value(&wb, 0, 2, 3), CellValue::Number(2.0));
        assert_eq!(value(&wb, 0, 3, 3), CellValue::Blank);
    }
}
