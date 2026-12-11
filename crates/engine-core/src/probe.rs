//! A frozen scratch copy of the committed workbook, where IronCalc itself
//! evaluates selector predicates and dynamic references.
//!
//! The copy holds every committed value, but no formula: each formula,
//! array anchor and spill cell becomes the constant IronCalc last computed
//! for it. Probe formulas are planted on scratch sheets appended after the
//! real ones, each at the row and column of the formula it asks about, so
//! relative references, `ROW()`, `COLUMN()` and implicit intersection see
//! the same position. IronCalc's unmodified `Model::evaluate` then runs only
//! the probes, reading committed values. The real model is never touched.

use std::collections::HashMap;
use std::sync::Arc;

use engine_base::expressions::parser::static_analysis::StaticResult;
use engine_base::expressions::parser::Node;
use engine_base::expressions::token::Error;
use engine_base::host_entropy;
use engine_base::types::{Cell, FormulaValue, SheetState, SpillValue, Worksheet};
use engine_base::Model;

use crate::lineage::FxMap;
use crate::Key;

/// The value a probe evaluated to.
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum Pv {
    Num(f64),
    Text(String),
    Bool(bool),
    /// An error, with IronCalc's message for it.
    Err(Error, String),
    /// Anything a scalar probe should not produce.
    Other,
}

pub(crate) struct Scratch {
    model: Model<'static>,
    /// Scratch sheet of each (real sheet, slot).
    sheets: FxMap<(u32, u32), u32>,
    /// Next free slot at each formula position.
    slots: FxMap<Key, u32>,
    /// Where each probe is planted, by probe id.
    cells: Vec<Key>,
    next_id: u32,
}

impl Scratch {
    pub(crate) fn new(model: &Model<'static>) -> Result<Scratch, String> {
        let mut workbook = model.workbook.clone();
        let mut strings: HashMap<String, i32> = workbook
            .shared_strings
            .iter()
            .enumerate()
            .map(|(i, s)| (s.clone(), i as i32))
            .collect();
        let mut text = |s: &str, shared: &mut Vec<String>| -> i32 {
            *strings.entry(s.to_string()).or_insert_with(|| {
                shared.push(s.to_string());
                shared.len() as i32 - 1
            })
        };
        let mut next_id = 1;
        for ws in &mut workbook.worksheets {
            next_id = next_id.max(ws.sheet_id + 1);
            let frozen: Vec<(i32, i32, Cell)> = ws
                .sheet_data
                .cells()
                .filter_map(|(row, col, cell)| {
                    let constant = match &*cell {
                        Cell::CellFormula { v, s, .. } | Cell::ArrayFormula { v, s, .. } => match v
                        {
                            FormulaValue::Number(v) => Cell::NumberCell { v: *v, s: *s },
                            FormulaValue::Boolean(v) => Cell::BooleanCell { v: *v, s: *s },
                            FormulaValue::Text(t) => Cell::SharedString {
                                si: text(t, &mut workbook.shared_strings),
                                s: *s,
                            },
                            FormulaValue::Error { ei, .. } => Cell::ErrorCell {
                                ei: ei.clone(),
                                s: *s,
                            },
                            FormulaValue::Unevaluated => Cell::EmptyCell { s: *s },
                        },
                        Cell::SpillCell { v, s, .. } => match v {
                            SpillValue::Number(v) => Cell::NumberCell { v: *v, s: *s },
                            SpillValue::Boolean(v) => Cell::BooleanCell { v: *v, s: *s },
                            SpillValue::Text(t) => Cell::SharedString {
                                si: text(t, &mut workbook.shared_strings),
                                s: *s,
                            },
                            SpillValue::Error(ei) => Cell::ErrorCell {
                                ei: ei.clone(),
                                s: *s,
                            },
                        },
                        _ => return None,
                    };
                    Some((row, col, constant))
                })
                .collect();
            for (row, col, cell) in frozen {
                ws.sheet_data.set_cell(row, col, cell);
            }
            ws.shared_formulas.clear();
            ws.conditional_formatting.clear();
        }
        let model = Model::from_workbook(workbook, "en")?;
        Ok(Scratch {
            model,
            sheets: FxMap::default(),
            slots: FxMap::default(),
            cells: Vec::new(),
            next_id,
        })
    }

    /// Plants `probe` at the position of the formula at `at`; returns its id.
    pub(crate) fn add(&mut self, at: Key, probe: Node) -> usize {
        let slot = self.slots.entry(at).or_insert(0);
        let key = (at.0, *slot);
        *slot += 1;
        let sheet = match self.sheets.get(&key) {
            Some(sheet) => *sheet,
            None => {
                let sheet = self.model.workbook.worksheets.len() as u32;
                let id = self.next_id;
                self.next_id += 1;
                self.model.workbook.worksheets.push(Worksheet {
                    cols: vec![],
                    rows: vec![],
                    comments: vec![],
                    dimension: "A1".to_string(),
                    merged_cells: vec![],
                    // Brackets cannot occur in a real sheet name.
                    name: format!("[probe {id}]"),
                    shared_formulas: vec![],
                    sheet_data: Default::default(),
                    sheet_id: id,
                    state: SheetState::Visible,
                    color: Default::default(),
                    frozen_columns: 0,
                    frozen_rows: 0,
                    show_grid_lines: false,
                    conditional_formatting: vec![],
                    links: HashMap::new(),
                });
                while self.model.parsed_formulas.len() <= sheet as usize {
                    self.model.parsed_formulas.push(Vec::new());
                }
                self.sheets.insert(key, sheet);
                sheet
            }
        };
        let formulas = &mut self.model.parsed_formulas[sheet as usize];
        let f = formulas.len() as i32;
        formulas.push((Arc::new(probe), StaticResult::Scalar));
        let ws = &mut self.model.workbook.worksheets[sheet as usize];
        ws.shared_formulas.push(String::new());
        ws.sheet_data.set_cell(
            at.1,
            at.2,
            Cell::CellFormula {
                f,
                s: 0,
                v: FormulaValue::Unevaluated,
            },
        );
        self.cells.push((sheet, at.1, at.2));
        self.cells.len() - 1
    }

    /// Evaluates every probe planted so far; values by probe id. The thread's
    /// entropy stream is left as it was.
    pub(crate) fn evaluate(&mut self) -> Vec<Pv> {
        let entropy = host_entropy::state();
        self.model.evaluate();
        host_entropy::reset(entropy);
        self.cells
            .iter()
            .map(|&(sheet, row, col)| {
                match self.model.workbook.worksheets[sheet as usize]
                    .sheet_data
                    .cell(row, col)
                    .as_deref()
                {
                    Some(Cell::CellFormula { v, .. }) => match v {
                        FormulaValue::Number(n) => Pv::Num(*n),
                        FormulaValue::Boolean(b) => Pv::Bool(*b),
                        FormulaValue::Text(t) => Pv::Text(t.clone()),
                        FormulaValue::Error { ei, d } => Pv::Err(ei.clone(), d.m.clone()),
                        FormulaValue::Unevaluated => Pv::Other,
                    },
                    _ => Pv::Other,
                }
            })
            .collect()
    }
}
