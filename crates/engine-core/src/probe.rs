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
    /// Probes before this id were evaluated and removed.
    retired: usize,
    /// Sheet IDs taken, real or scratch.
    used_ids: FxMap<u32, ()>,
}

/// Scratch sheets are named `[probe N]`: brackets cannot occur in a real
/// sheet name.
const SCRATCH_PREFIX: &str = "[probe ";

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
        let mut used_ids = FxMap::default();
        for ws in &mut workbook.worksheets {
            used_ids.insert(ws.sheet_id, ());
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
            retired: 0,
            used_ids,
        })
    }

    pub(crate) fn is_scratch_name(name: &str) -> bool {
        name.starts_with(SCRATCH_PREFIX)
    }

    /// Whether reference text could name a scratch sheet.
    pub(crate) fn mentions_scratch(text: &str) -> bool {
        text.to_lowercase().contains(SCRATCH_PREFIX)
    }

    /// The smallest sheet ID no sheet has, found by checked counting rather
    /// than past the largest user ID, which may be `u32::MAX`.
    fn free_id(&mut self) -> Option<u32> {
        let mut id: u32 = 1;
        while self.used_ids.contains_key(&id) {
            id = id.checked_add(1)?;
        }
        self.used_ids.insert(id, ());
        Some(id)
    }

    /// Plants `probe` at the position of the formula at `at`; returns its
    /// id, or `None` if no sheet ID is left for a new scratch sheet.
    pub(crate) fn add(&mut self, at: Key, probe: Node) -> Option<usize> {
        let slot = self.slots.entry(at).or_insert(0);
        let key = (at.0, *slot);
        *slot += 1;
        let sheet = match self.sheets.get(&key) {
            Some(sheet) => *sheet,
            None => {
                let sheet = u32::try_from(self.model.workbook.worksheets.len()).ok()?;
                let id = self.free_id()?;
                self.model.workbook.worksheets.push(Worksheet {
                    cols: vec![],
                    rows: vec![],
                    comments: vec![],
                    dimension: "A1".to_string(),
                    merged_cells: vec![],
                    name: format!("{SCRATCH_PREFIX}{id}]"),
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
        Some(self.cells.len() - 1)
    }

    /// Evaluates every probe planted since the last evaluation; values by
    /// probe id (earlier probes, already answered and removed, read as
    /// `Other`). The thread's entropy stream is left as it was.
    pub(crate) fn evaluate(&mut self) -> Vec<Pv> {
        let entropy = host_entropy::state();
        self.model.evaluate();
        host_entropy::reset(entropy);
        let retired = self.retired;
        self.retired = self.cells.len();
        let worksheets = &mut self.model.workbook.worksheets;
        self.cells
            .iter()
            .enumerate()
            .map(|(id, &(sheet, row, col))| {
                if id < retired {
                    return Pv::Other;
                }
                let data = &mut worksheets[sheet as usize].sheet_data;
                let value = match data.cell(row, col).as_deref() {
                    Some(Cell::CellFormula { v, .. }) => match v {
                        FormulaValue::Number(n) => Pv::Num(*n),
                        FormulaValue::Boolean(b) => Pv::Bool(*b),
                        FormulaValue::Text(t) => Pv::Text(t.clone()),
                        FormulaValue::Error { ei, d } => Pv::Err(ei.clone(), d.m.clone()),
                        FormulaValue::Unevaluated => Pv::Other,
                    },
                    _ => return Pv::Other,
                };
                // Answered: the next round's evaluation need not run it again.
                data.remove_cell(row, col);
                value
            })
            .collect()
    }
}
