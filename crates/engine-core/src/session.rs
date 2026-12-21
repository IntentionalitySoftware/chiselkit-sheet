//! Trusted session support: keep the imported model and use the same transaction
//! and evaluation path as a newly created workbook.

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::token::TokenType;
use engine_base::expressions::utils::number_to_column;
use engine_base::language::get_language;
use engine_base::locale::get_locale;
use engine_base::types::{Cell, NamedFunction, Workbook as ImportedWorkbook, Worksheet};
use engine_base::Model;

use crate::semantic::{name_area, Area};
use crate::{
    capability, import_model, recalculate_model, Edit, MutationDiff, Workbook, LANGUAGE, LOCALE,
};

const MAX_READ: u64 = 10_000;

pub enum Definition<'a> {
    Formula(&'a str),
    Lambda(&'a NamedFunction),
}

pub struct SessionName<'a> {
    pub name: &'a str,
    pub scope: Option<u32>,
    pub hidden: bool,
    pub definition: Definition<'a>,
}

#[derive(Clone, Copy)]
pub(crate) enum Extent {
    Fixed,
    WholeRows,
    WholeColumns,
}

impl Extent {
    fn of(expression: &str) -> Self {
        let address = expression.rsplit('!').next().unwrap_or(expression);
        let Some((first, _)) = address.split_once(':') else {
            return Self::Fixed;
        };
        let first = first.trim_matches(['$', ' ', '(', '=']);
        if first.bytes().all(|b| b.is_ascii_alphabetic()) {
            Self::WholeColumns
        } else if first.bytes().all(|b| b.is_ascii_digit()) {
            Self::WholeRows
        } else {
            Self::Fixed
        }
    }
}

pub struct Reference<'a> {
    pub(crate) area: Area,
    pub(crate) extent: Extent,
    worksheet: &'a Worksheet,
}

impl Reference<'_> {
    pub fn sheet_id(&self) -> u32 {
        self.worksheet.sheet_id
    }

    pub fn sheet(&self) -> u32 {
        self.area.sheet
    }

    pub fn bounds(&self) -> (i32, i32, i32, i32) {
        let a = self.area;
        (a.top, a.left, a.bottom, a.right)
    }

    pub fn canonical(&self) -> String {
        let a = self.area;
        let name = &self.worksheet.name;
        let corner = |row, col| format!("${}${row}", number_to_column(col).unwrap());
        let mut result = format!("'{}'!{}", name.replace('\'', "''"), corner(a.top, a.left));
        if !a.is_cell() {
            result.push(':');
            result.push_str(&corner(a.bottom, a.right));
        }
        result
    }

    pub fn edit(&self, input: &str) -> Result<Edit, &'static str> {
        if !self.area.is_cell() {
            return Err("NotSingleCell");
        }
        Ok(Edit::Set {
            sheet_id: self.sheet_id(),
            row: self.area.top,
            col: self.area.left,
            input: input.to_owned(),
        })
    }

    pub fn read_size(&self, limit: u64) -> Result<(i32, i32), &'static str> {
        if !(1..=MAX_READ).contains(&limit) {
            return Err("InvalidRequest");
        }
        let a = self.area;
        let mut rows = a.bottom - a.top + 1;
        let mut cols = a.right - a.left + 1;
        if !matches!(self.extent, Extent::Fixed) {
            let last = self
                .worksheet
                .sheet_data
                .cells()
                .filter_map(|(r, c, cell)| {
                    if !a.contains(r, c) || matches!(*cell, Cell::EmptyCell { .. }) {
                        return None;
                    }
                    Some(if matches!(self.extent, Extent::WholeRows) {
                        c
                    } else {
                        r
                    })
                })
                .max()
                .unwrap_or(0);
            if matches!(self.extent, Extent::WholeRows) {
                cols = last;
            } else {
                rows = last;
            }
        }
        if rows as u64 > MAX_READ || rows as u64 * cols as u64 > limit {
            return Err("ReadLimitExceeded");
        }
        Ok((rows, cols))
    }
}

impl Workbook {
    pub fn from_import(file: ImportedWorkbook, clock_ms: i64, seed: u64) -> Result<Self, String> {
        let ids = file.get_worksheet_ids();
        if ids.is_empty()
            || ids
                .iter()
                .enumerate()
                .any(|(i, id)| *id == 0 || ids[..i].contains(id))
            || file
                .defined_names
                .iter()
                .filter_map(|n| n.sheet_id)
                .chain(file.named_functions.iter().filter_map(|n| n.sheet_id))
                .any(|id| !ids.contains(&id))
        {
            return Err("invalid sheet catalog".into());
        }
        let invalid_style = |s: i32| s as usize >= file.styles.cell_xfs.len();
        for sheet in &file.worksheets {
            if sheet
                .rows
                .iter()
                .any(|r| r.custom_format && invalid_style(r.s))
                || sheet
                    .cols
                    .iter()
                    .any(|c| c.style.is_some_and(invalid_style))
                || sheet
                    .sheet_data
                    .cells()
                    .any(|(_, _, c)| invalid_style(c.get_style()))
            {
                return Err("invalid style index".into());
            }
        }
        let mut model = import_model(file)?;
        recalculate_model(&mut model, clock_ms, seed);
        let mut book = Self::from_model(model);
        let file = &book.model.workbook;
        book.names = file
            .defined_names
            .iter()
            .filter(|n| n.sheet_id.is_none())
            .map(|n| (n.name.clone(), n.formula.clone()))
            .collect();
        book.name_nesting = file
            .defined_names
            .iter()
            .map(|n| &n.formula)
            .chain(file.named_functions.iter().map(|n| &n.formula))
            .map(|s| capability::nesting_of(s.trim_start_matches('=')))
            .max()
            .unwrap_or(0);
        let mut formulas = Vec::new();
        for (index, sheet) in file.worksheets.iter().enumerate() {
            for (r, c, cell) in sheet.sheet_data.cells() {
                if cell.has_formula() {
                    let key = (index as u32, r, c);
                    if let Some(input) = book.model.get_cell_formula(key.0, r, c)? {
                        formulas.push((key, input));
                    }
                }
            }
        }
        for (key, formula) in formulas {
            book.record_input(key, &formula);
        }
        Ok(book)
    }

    /// A blank workbook (Sheet1, ID 1) whose cells hold `cells` as M2 user
    /// input, `(row, column, input)`, evaluated as load transaction 0.
    pub fn from_inputs(
        cells: Vec<(i32, i32, String)>,
        clock_ms: i64,
        seed: u64,
    ) -> Result<Self, String> {
        let mut book = Self::new()?;
        let ops: Vec<Edit> = cells
            .into_iter()
            .map(|(row, col, input)| Edit::Set {
                sheet_id: 1,
                row,
                col,
                input,
            })
            .collect();
        book.validate(&ops, seed)?;
        {
            let _host = crate::HostScope::install(clock_ms, seed);
            for op in &ops {
                if let Edit::Set {
                    row, col, input, ..
                } = op
                {
                    book.model.set_user_input(0, *row, *col, input.clone())?;
                    book.record_input((0, *row, *col), input);
                }
            }
            if crate::M5 {
                let host = book.host(clock_ms, seed, 0);
                crate::recalc::recalculate(&mut book.model, &host);
            } else {
                book.model.evaluate();
            }
        }
        Ok(book)
    }

    /// The committed transaction count: 0 after the load.
    pub fn tx(&self) -> u64 {
        self.tx_id
    }

    /// Every authored or nonblank cell, `(sheet_id, row, column)`, sorted.
    pub fn populated_cells(&self) -> Vec<(u32, i32, i32)> {
        let catalog = self.sheet_catalog();
        let mut cells = self.cell_addresses();
        cells.sort_unstable();
        cells.dedup();
        cells
            .into_iter()
            .filter(|&(s, r, c)| {
                let index = catalog.iter().position(|x| x.0 == s).unwrap_or_default() as u32;
                self.cell_input(s, r, c)
                    .ok()
                    .flatten()
                    .is_some_and(|v| !v.is_empty())
                    || !matches!(self.cell_value(index, r, c), Ok(crate::CellValue::Blank))
            })
            .collect()
    }

    /// The cells of `cell_addresses` on one sheet whose row is from
    /// `first_row` to `last_row`, both included, `(row, column)`, sorted.
    pub fn cell_addresses_in_rows(&self, sheet_id: u32, first_row: i32, last_row: i32) -> Vec<(i32, i32)> {
        let Some(sheet) = self.index(sheet_id) else {
            return Vec::new();
        };
        let mut cells: std::collections::BTreeSet<(i32, i32)> = self
            .inputs
            .range((sheet, first_row, i32::MIN)..=(sheet, last_row, i32::MAX))
            .map(|(&(_, r, c), _)| (r, c))
            .collect();
        let data = &self.model.workbook.worksheets[sheet as usize].sheet_data;
        for row in first_row..=last_row {
            cells.extend(data.columns_in_row(row).into_iter().map(|c| (row, c)));
        }
        cells.into_iter().collect()
    }

    pub fn model(&self) -> &Model<'static> {
        &self.model
    }

    pub fn session_names(&self) -> impl Iterator<Item = SessionName<'_>> {
        let file = &self.model.workbook;
        let ordinary = file.defined_names.iter().map(|n| SessionName {
            name: &n.name,
            scope: n.sheet_id,
            hidden: n.hidden,
            definition: Definition::Formula(&n.formula),
        });
        let functions = file.named_functions.iter().map(|f| SessionName {
            name: &f.name,
            scope: f.sheet_id,
            hidden: f.hidden,
            definition: Definition::Lambda(f),
        });
        ordinary.chain(functions)
    }

    /// A qualified lookup prefers the local scope, then the workbook. Bare
    /// host references have no formula context to disambiguate scopes. Both
    /// the parser's lowercase lookup and evaluation's uppercased keys must
    /// identify the same unique definition before a write can be authorized.
    fn resolve_name(&self, name: &str, scope: Option<u32>) -> Result<(Area, Extent), &'static str> {
        let file = &self.model.workbook;
        let lower = name.to_lowercase();
        let upper = name.to_uppercase();
        let matches = |key: &str| {
            let parsed = key.to_lowercase();
            parsed == lower || parsed.to_uppercase() == upper || key.to_uppercase() == upper
        };
        let selected = scope.filter(|id| {
            self.session_names()
                .any(|n| n.scope == Some(*id) && matches(n.name))
        });
        let mut names = self
            .session_names()
            .filter(|n| (scope.is_none() || n.scope == selected) && matches(n.name));
        let mut tables = file.tables.keys().filter(|key| matches(key));
        if selected.is_none() && tables.next().is_some() {
            if tables.next().is_some() || names.next().is_some() {
                return Err("AmbiguousName");
            }
            return Err("NonRangeName");
        }
        let Some(n) = names.next() else {
            let letters = name.bytes().take_while(u8::is_ascii_alphabetic).count();
            let digits = &name[letters..];
            if (1..=3).contains(&letters)
                && !digits.is_empty()
                && digits.bytes().all(|b| b.is_ascii_digit())
            {
                return Err("InvalidReference");
            }
            return Err("MissingName");
        };
        if names.next().is_some() || n.name.to_lowercase() != lower || lower.to_uppercase() != upper
        {
            return Err("AmbiguousName");
        }
        let Definition::Formula(formula) = n.definition else {
            return Err("NonRangeName");
        };
        let area = name_area(formula, &file.get_worksheet_names()).ok_or("NonRangeName")?;
        Ok((area, Extent::of(formula)))
    }

    pub fn resolve_reference(&self, reference: &str) -> Result<Reference<'_>, &'static str> {
        let file = &self.model.workbook;
        let tab = |name: Option<&str>| match name {
            None => Ok(0),
            Some(name) => {
                let upper = name.to_uppercase();
                file.worksheets
                    .iter()
                    .position(|s| s.name.to_uppercase() == upper)
                    .map(|i| i as u32)
                    .ok_or("MissingSheet")
            }
        };
        let mut lexer = Lexer::new(
            reference,
            LexerMode::A1,
            get_locale(LOCALE).map_err(|_| "InvalidReference")?,
            get_language(LANGUAGE).map_err(|_| "InvalidReference")?,
        );
        let token = lexer.next_token();
        if lexer.next_token() != TokenType::EOF {
            return Err("InvalidReference");
        }
        let (area, extent) = match token {
            TokenType::Reference {
                sheet, row, column, ..
            } => (
                Area::new(tab(sheet.as_deref())?, (row, column), (row, column))
                    .ok_or("InvalidReference")?,
                Extent::Fixed,
            ),
            TokenType::Range { sheet, left, right } => (
                Area::new(
                    tab(sheet.as_deref())?,
                    (left.row, left.column),
                    (right.row, right.column),
                )
                .ok_or("InvalidReference")?,
                Extent::of(reference),
            ),
            TokenType::Ident(name) => self.resolve_name(&name, None)?,
            TokenType::QualifiedIdent { sheet, name } => {
                self.resolve_name(&name, Some(self.ids[tab(Some(&sheet))? as usize]))?
            }
            _ => return Err("InvalidReference"),
        };
        Ok(Reference {
            area,
            extent,
            worksheet: &file.worksheets[area.sheet as usize],
        })
    }

    /// Publish only a completed M2 batch. IronCalc can still reject a write
    /// after admission (for example, a covered cell in an imported merge).
    pub fn apply_session_batch(
        &mut self,
        edits: Vec<Edit>,
        clock_ms: i64,
        seed: u64,
    ) -> Result<MutationDiff, String> {
        let mut model = Model::from_workbook(self.model.workbook.clone(), LANGUAGE)?;
        for (parsed, original) in model
            .parsed_formulas
            .iter_mut()
            .zip(&self.model.parsed_formulas)
        {
            for (formula, source) in parsed.iter_mut().zip(original) {
                formula.0 = source.0.clone();
            }
        }
        let mut staged = Self {
            tx_id: self.tx_id,
            inputs: self.inputs.clone(),
            nesting: self.nesting.clone(),
            nesting_counts: self.nesting_counts.clone(),
            name_nesting: self.name_nesting,
            names: self.names.clone(),
            last_tx: self.last_tx.clone(),
            overrides: self.overrides.clone(),
            max_sheet_id: self.max_sheet_id,
            m11: self.m11,
            ..Self::from_model(model)
        };
        let (diff, _) = staged.apply_batch(edits, clock_ms, seed)?;
        *self = staged;
        Ok(diff)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::CellValue;
    use engine_base::types::MergedCell;

    #[test]
    fn a_late_covered_cell_does_not_publish_a_partial_batch() {
        let mut original = Workbook::new().unwrap();
        original.set_user_input(0, 1, 1, "=1+1").unwrap();
        let mut file = original.model.workbook;
        file.worksheets[0].merged_cells.push(MergedCell {
            row: 1,
            column: 2,
            width: 2,
            height: 1,
        });
        let mut book = Workbook::from_import(file, 0, 0).unwrap();
        let write = book.resolve_reference("A1").unwrap().edit("5").unwrap();
        let covered = book.resolve_reference("C1").unwrap().edit("7").unwrap();
        assert!(book
            .apply_session_batch(vec![write.clone(), covered], 0, 0)
            .is_err());
        assert_eq!(book.cell_input(1, 1, 1).unwrap().as_deref(), Some("=1+1"));
        let diff = book.apply_session_batch(vec![write], 0, 0).unwrap();
        assert_eq!(diff.tx_id, 1);
        assert_eq!(diff.changed_inputs[0].before, CellValue::Number(2.0));
    }

    #[test]
    fn clipping_counts_spills_not_styles_and_only_on_implicit_axes() {
        let mut book = Workbook::new().unwrap();
        let set = book
            .resolve_reference("C2")
            .unwrap()
            .edit("=SEQUENCE(3)")
            .unwrap();
        book.apply_session_batch(vec![set], 0, 0).unwrap();
        book.model.workbook.worksheets[0]
            .sheet_data
            .set_cell(99, 3, Cell::EmptyCell { s: 0 });
        let size = |s| book.resolve_reference(s).unwrap().read_size(4);
        assert_eq!(size("C:C"), Ok((4, 1)));
        assert_eq!(size("4:4"), Ok((1, 3)));
        assert_eq!(size("D:D"), Ok((0, 1)));
        assert_eq!(size("5:5"), Ok((1, 0)));
        assert_eq!(size("$C$1:$C$1048576"), Err("ReadLimitExceeded"));
        assert_eq!(size("A1:XFD1048576"), Err("ReadLimitExceeded"));
    }

    #[test]
    fn different_parser_keys_with_the_same_evaluation_key_are_not_writable() {
        let mut file = Workbook::new().unwrap().model.workbook;
        for (name, row) in [("Straße", 1), ("Strasse", 2)] {
            file.defined_names.push(engine_base::types::DefinedName {
                name: name.into(),
                formula: format!("Sheet1!$A${row}"),
                sheet_id: None,
                hidden: false,
                comment: String::new(),
            });
        }
        let book = Workbook::from_import(file, 0, 0).unwrap();
        for reference in ["Straße", "STRASSE", "Sheet1!strasse"] {
            assert_eq!(
                book.resolve_reference(reference).err(),
                Some("AmbiguousName")
            );
        }
    }
}
