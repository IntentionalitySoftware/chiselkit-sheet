//! M11 (docs/contracts/m11.md §2, §4, §5): ordered batches of cell, format,
//! structure, tab and name entries, the grid state behind change data, and
//! the transition edit list behind `previous` and `revertTo`.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Mutex, OnceLock};

use engine_base::expressions::parser::stringify::{to_english_string, to_rc_format};
use engine_base::expressions::parser::{new_parser_english, Node};
use engine_base::expressions::types::CellReferenceRC;
use engine_base::expressions::utils::number_to_column;
use engine_base::language::get_language;
use engine_base::number_format::get_num_fmt;
use engine_base::types::{ArrayKind, Cell};
use engine_base::{DefinedNameEntry, Model};
use serde_json::{json, Value};

use crate::session::Extent;
use crate::{
    capability, recalc, CellValue, Edit, Key, MutationDiff, Workbook, LANGUAGE, LAST_COLUMN,
    LAST_ROW, LOCALE, M5, TIMEZONE,
};

pub const MAX_FORMAT_CELLS: i64 = 10_000;
/// The sheet name of a reference to a deleted tab (`#REF!A5`).
const DELETED_SHEET: &str = "#REF";

/// A structural change, by stable sheet ID (M11 §4 `Structural`).
#[derive(Clone, Debug, PartialEq)]
pub struct Structural {
    pub op: &'static str,
    pub sheet_id: u32,
    pub at: i32,
    pub count: i32,
}

impl Structural {
    pub fn to_json(&self) -> Value {
        match self.op {
            "addSheet" | "deleteSheet" => json!({"op": self.op, "sheet_id": self.sheet_id}),
            _ => {
                json!({"op": self.op, "sheet_id": self.sheet_id, "at": self.at, "count": self.count})
            }
        }
    }
}

#[derive(Clone, Copy)]
enum Shift {
    Rows { sheet: u32, at: i32, count: i32 },
    Cols { sheet: u32, at: i32, count: i32 },
    AddSheet { index: u32 },
    DelSheet { index: u32 },
    Move { from: u32, to: u32 },
}

fn shift_line(v: i32, at: i32, count: i32) -> Option<i32> {
    if count > 0 {
        Some(if v >= at { v + count } else { v })
    } else {
        let n = -count;
        if v >= at && v < at + n {
            None
        } else if v >= at + n {
            Some(v - n)
        } else {
            Some(v)
        }
    }
}

fn remap(shift: Shift, (s, r, c): Key) -> Option<Key> {
    match shift {
        Shift::Rows { sheet, at, count } if s == sheet => {
            shift_line(r, at, count).map(|r| (s, r, c))
        }
        Shift::Cols { sheet, at, count } if s == sheet => {
            shift_line(c, at, count).map(|c| (s, r, c))
        }
        Shift::Rows { .. } | Shift::Cols { .. } => Some((s, r, c)),
        Shift::AddSheet { index } => Some((if s >= index { s + 1 } else { s }, r, c)),
        Shift::DelSheet { index } => {
            if s == index {
                None
            } else {
                Some((if s > index { s - 1 } else { s }, r, c))
            }
        }
        Shift::Move { from, to } => {
            let s2 = if s == from {
                to
            } else if from < to && s > from && s <= to {
                s - 1
            } else if from > to && s >= to && s < from {
                s + 1
            } else {
                s
            };
            Some((s2, r, c))
        }
    }
}

fn structure(reason: &str) -> String {
    format!("InvalidStructure:{reason}")
}

fn s<'a>(v: &'a Value, key: &str) -> Result<&'a str, String> {
    v[key].as_str().ok_or_else(|| "InvalidRequest".to_string())
}

/// Excel's tab name rules.
pub fn valid_tab_name(name: &str) -> bool {
    let n = name.chars().count();
    (1..=31).contains(&n)
        && !name.contains([':', '\\', '/', '?', '*', '[', ']'])
        && !name.starts_with('\'')
        && !name.ends_with('\'')
}

pub fn canonical(name: &str, row: i32, col: i32) -> String {
    format!(
        "'{}'!${}${}",
        name.replace('\'', "''"),
        number_to_column(col).unwrap_or_default(),
        row
    )
}

fn quoted(name: &str) -> String {
    format!("'{}'", name.replace('\'', "''"))
}

pub fn format_name(num_fmt: &str) -> String {
    if num_fmt.eq_ignore_ascii_case("general") {
        "General".to_string()
    } else {
        num_fmt.to_string()
    }
}

/// One cell's state for change data (M11 §4 CellState, without the address).
#[derive(Clone, Debug, PartialEq)]
pub struct CellState {
    pub value: Value,
    pub formula: Option<String>,
    pub format: String,
    pub display: String,
    pub spill: Option<(i32, i32)>,
}

impl CellState {
    pub fn empty() -> Self {
        CellState {
            value: json!(["blank"]),
            formula: None,
            format: "General".into(),
            display: String::new(),
            spill: None,
        }
    }
    pub fn to_json(&self, (sheet_id, row, col): (u32, i32, i32)) -> Value {
        json!({"sheet_id": sheet_id, "row": row, "col": col, "value": self.value,
            "formula": self.formula, "format": self.format, "display": self.display,
            "spill": self.spill.map(|(r, c)| json!({"rows": r, "cols": c}))})
    }
}

pub type Grid = BTreeMap<(u32, i32, i32), CellState>;

impl Workbook {
    /// An independent copy of this workbook (as the staging of M8 batches).
    pub fn clone_book(&self) -> Result<Workbook, String> {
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
        Ok(Self {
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
        })
    }

    pub fn is_m11(&self) -> bool {
        self.m11
    }

    /// The state of one cell by tab index.
    pub fn cell_state(&self, sheet: u32, row: i32, col: i32) -> CellState {
        let value = self
            .cell_value(sheet, row, col)
            .map(|v| serde_json::to_value(&v).unwrap_or(Value::Null))
            .unwrap_or(json!(["blank"]));
        let cell = self.model.workbook.worksheets[sheet as usize].cell(row, col);
        let cell = cell.as_deref();
        let formula = match cell {
            Some(c) if c.get_formula().is_some() => {
                self.model.get_cell_formula(sheet, row, col).ok().flatten()
            }
            _ => None,
        };
        let spill = match cell {
            Some(Cell::ArrayFormula {
                r,
                kind: ArrayKind::Dynamic,
                ..
            }) if *r != (1, 1) => Some((r.1, r.0)),
            _ => None,
        };
        let format = self
            .model
            .get_style_for_cell(sheet, row, col)
            .map(|s| format_name(&s.num_fmt))
            .unwrap_or_else(|_| "General".into());
        let system = self.model.get_date_system();
        let display = match self.cell_value(sheet, row, col) {
            Ok(CellValue::Number(x)) => crate::display::number(x, &format, system),
            Ok(CellValue::Text(text)) => crate::display::text(&text, &format),
            _ => self
                .model
                .get_formatted_cell_value(sheet, row, col)
                .unwrap_or_default(),
        };
        CellState {
            value,
            formula,
            format,
            display,
            spill,
        }
    }

    /// Every cell whose state is not the empty state, keyed by sheet ID.
    pub fn grid(&self) -> Grid {
        let empty = CellState::empty();
        let mut grid = Grid::new();
        for (index, ws) in self.model.workbook.worksheets.iter().enumerate() {
            for (row, col, _) in ws.sheet_data.cells() {
                let state = self.cell_state(index as u32, row, col);
                if state != empty {
                    grid.insert((ws.sheet_id, row, col), state);
                }
            }
        }
        grid
    }

    /// The states of the given cells (sheet ID keyed), empty included.
    pub fn grid_of(&self, keys: &BTreeSet<(u32, i32, i32)>) -> Grid {
        keys.iter()
            .filter_map(|&(id, r, c)| {
                self.index(id)
                    .map(|i| ((id, r, c), self.cell_state(i, r, c)))
            })
            .collect()
    }

    /// The dynamic anchors, by sheet ID.
    pub fn anchors(&self) -> BTreeSet<(u32, i32, i32)> {
        let mut out = BTreeSet::new();
        for ws in &self.model.workbook.worksheets {
            for (row, col, cell) in ws.sheet_data.cells() {
                if matches!(&*cell, Cell::ArrayFormula { .. }) {
                    out.insert((ws.sheet_id, row, col));
                }
            }
        }
        out
    }

    /// Effective cell inputs, by sheet ID: the recorded input, else a
    /// round-trippable user-input string synthesized from the stored cell.
    pub fn input_map(&self) -> BTreeMap<(u32, i32, i32), String> {
        let mut out = BTreeMap::new();
        for (&(s, r, c), input) in &self.inputs {
            if !input.is_empty() {
                out.insert((self.ids[s as usize], r, c), input.to_string());
            }
        }
        let mut probe: Option<Model<'static>> = None;
        let mut string_quotes: BTreeMap<i32, bool> = BTreeMap::new();
        for (index, ws) in self.model.workbook.worksheets.iter().enumerate() {
            for (row, col, cell) in ws.sheet_data.cells() {
                let key = (ws.sheet_id, row, col);
                if out.contains_key(&key) {
                    continue;
                }
                if let Some(content) = self.synthesized_cell_input(
                    index as u32,
                    row,
                    col,
                    &cell,
                    &mut probe,
                    &mut string_quotes,
                ) {
                    out.insert(key, content);
                }
            }
        }
        out
    }

    fn probe_model(&self) -> Option<Model<'static>> {
        let mut probe = Model::new_empty("probe", LOCALE, TIMEZONE, LANGUAGE).ok()?;
        probe.workbook.settings = self.model.workbook.settings.clone();
        Some(probe)
    }

    fn string_needs_quote(&self, text: &str, probe: &mut Option<Model<'static>>) -> bool {
        if text.is_empty() || text.starts_with('\'') || capability::formula_text(text).is_some() {
            return true;
        }
        if probe.is_none() {
            *probe = self.probe_model();
        }
        let Some(probe) = probe.as_mut() else {
            return true;
        };
        probe.workbook.worksheets[0].sheet_data = Default::default();
        probe.workbook.worksheets[0].links.clear();
        if probe.set_user_input(0, 1, 1, text.to_owned()).is_err() {
            return true;
        }
        match probe.workbook.worksheets[0].cell(1, 1).as_deref() {
            Some(Cell::SharedString { si, .. }) => {
                probe
                    .workbook
                    .shared_strings
                    .get(*si as usize)
                    .map(String::as_str)
                    != Some(text)
            }
            _ => true,
        }
    }

    /// Synthesizes a round-trippable `set_user_input` string directly from a
    /// typed `Cell` variant when no authored input is recorded in `self.inputs`.
    fn synthesized_cell_input(
        &self,
        sheet: u32,
        row: i32,
        col: i32,
        cell: &Cell,
        probe: &mut Option<Model<'static>>,
        string_quotes: &mut BTreeMap<i32, bool>,
    ) -> Option<String> {
        match cell {
            Cell::EmptyCell { .. } | Cell::SpillCell { .. } => None,
            Cell::CellFormula { .. } | Cell::ArrayFormula { .. } => self
                .model
                .get_cell_formula(sheet, row, col)
                .ok()
                .flatten()
                .filter(|s| !s.is_empty()),
            Cell::NumberCell { v, .. } => Some(v.to_string()),
            Cell::BooleanCell { v, .. } => Some(if *v { "TRUE" } else { "FALSE" }.to_string()),
            Cell::ErrorCell { ei, .. } => Some(
                get_language(LANGUAGE)
                    .map(|lang| ei.to_localized_error_string(lang))
                    .unwrap_or_else(|_| ei.to_string()),
            ),
            Cell::SharedString { si, .. } => {
                let text = self
                    .model
                    .workbook
                    .shared_strings
                    .get(*si as usize)
                    .map(String::as_str)
                    .unwrap_or("");
                let has_quote_prefix = self
                    .model
                    .get_style_for_cell(sheet, row, col)
                    .is_ok_and(|style| style.quote_prefix);
                let needs_quote = has_quote_prefix
                    || *string_quotes
                        .entry(*si)
                        .or_insert_with(|| self.string_needs_quote(text, probe));
                Some(if needs_quote {
                    format!("'{text}")
                } else {
                    text.to_string()
                })
            }
        }
    }

    /// Rewrites sheet-qualified deleted references (`'Old'!#REF!`) when a tab
    /// is renamed or deleted (`new_name == "#REF"` collapses to bare `#REF!`).
    fn rename_gone_sheet(&mut self, old_name: &str, new_name: &str) {
        let old_upper = old_name.to_uppercase();
        for (sheet, parsed) in self.model.parsed_formulas.iter_mut().enumerate() {
            for (fi, (node, _)) in parsed.iter_mut().enumerate() {
                let mut cloned = (**node).clone();
                if rename_gone_in_node(&mut cloned, &old_upper, new_name) {
                    *node = std::sync::Arc::new(cloned);
                    self.model.workbook.worksheets[sheet].shared_formulas[fi] = to_rc_format(node);
                }
            }
        }
        if !self
            .model
            .workbook
            .defined_names
            .iter()
            .any(|dn| dn.formula.contains("#REF!"))
        {
            return;
        }
        let mut parser = new_parser_english(
            self.model.workbook.get_worksheet_names(),
            self.model.workbook.get_defined_names_with_scope(),
            self.model.workbook.tables.clone(),
        );
        let sheet = self
            .model
            .workbook
            .worksheets
            .first()
            .map(|ws| ws.name.clone())
            .unwrap_or_else(|| "Sheet1".to_string());
        let ctx = CellReferenceRC {
            sheet,
            row: 1,
            column: 1,
        };
        for dn in &mut self.model.workbook.defined_names {
            if !dn.formula.contains("#REF!") {
                continue;
            }
            let had_eq = dn.formula.starts_with('=');
            let body = dn.formula.strip_prefix('=').unwrap_or(&dn.formula);
            let mut node = parser.parse(body, &ctx);
            if !matches!(node, Node::ParseErrorKind { .. })
                && rename_gone_in_node(&mut node, &old_upper, new_name)
            {
                let updated = to_english_string(&node, &ctx);
                dn.formula = if had_eq {
                    format!("={updated}")
                } else {
                    updated
                };
            }
        }
    }

    /// Non-General formats of stored cells, by sheet ID.
    pub fn format_map(&self) -> BTreeMap<(u32, i32, i32), String> {
        let mut out = BTreeMap::new();
        for (index, ws) in self.model.workbook.worksheets.iter().enumerate() {
            for (row, col, _) in ws.sheet_data.cells() {
                if let Ok(style) = self.model.get_style_for_cell(index as u32, row, col) {
                    if !style.num_fmt.eq_ignore_ascii_case("general") {
                        out.insert((ws.sheet_id, row, col), style.num_fmt.clone());
                    }
                }
            }
        }
        out
    }

    /// Defined names (not named functions): (UPPER name, scope sheet ID) -> (name, formula).
    fn name_map(&self) -> BTreeMap<(String, Option<u32>), (String, String)> {
        self.model
            .workbook
            .defined_names
            .iter()
            .map(|n| {
                (
                    (n.name.to_uppercase(), n.sheet_id),
                    (n.name.clone(), n.formula.clone()),
                )
            })
            .collect()
    }

    fn tab_index(&self, name: &str) -> Result<u32, String> {
        let upper = name.to_uppercase();
        self.model
            .workbook
            .worksheets
            .iter()
            .position(|w| w.name.to_uppercase() == upper)
            .map(|i| i as u32)
            .ok_or_else(|| "MissingSheet".to_string())
    }

    fn apply_shift(
        &mut self,
        shift: Shift,
        written: &mut BTreeSet<Key>,
        touched: &mut BTreeSet<Key>,
    ) {
        let inputs = std::mem::take(&mut self.inputs);
        self.inputs = inputs
            .into_iter()
            .filter_map(|(k, v)| remap(shift, k).map(|k| (k, v)))
            .collect();
        let last = std::mem::take(&mut self.last_tx);
        self.last_tx = last
            .into_iter()
            .filter_map(|(k, v)| remap(shift, k).map(|k| (k, v)))
            .collect();
        let over = std::mem::take(&mut self.overrides);
        self.overrides = over.into_iter().filter_map(|k| remap(shift, k)).collect();
        *written = written.iter().filter_map(|k| remap(shift, *k)).collect();
        *touched = touched.iter().filter_map(|k| remap(shift, *k)).collect();
    }

    fn formula_texts(&self) -> BTreeMap<Key, String> {
        let mut out = BTreeMap::new();
        for (index, ws) in self.model.workbook.worksheets.iter().enumerate() {
            for (row, col, cell) in ws.sheet_data.cells() {
                if cell.get_formula().is_some() {
                    if let Ok(Some(f)) = self.model.get_cell_formula(index as u32, row, col) {
                        out.insert((index as u32, row, col), f);
                    }
                }
            }
        }
        out
    }

    /// After a structural op: inputs of formula cells whose text the op changed take the new text.
    fn refresh_inputs(&mut self, before: BTreeMap<Key, String>, shifts: &[Shift]) {
        for (key, text) in before {
            let mut k = Some(key);
            for sh in shifts {
                k = k.and_then(|k| remap(*sh, k));
            }
            let Some(k) = k else { continue };
            let now = self.model.get_cell_formula(k.0, k.1, k.2).ok().flatten();
            if let Some(now) = now {
                if now != text && self.inputs.contains_key(&k) {
                    self.inputs.insert(k, std::sync::Arc::from(now.as_str()));
                }
            }
        }
    }

    fn rebuild_meta(&mut self) {
        self.ids = self
            .model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.sheet_id)
            .collect();
        self.nesting = Default::default();
        self.nesting_counts = BTreeMap::new();
        if M5 {
            let keys: Vec<(Key, std::sync::Arc<str>)> =
                self.inputs.iter().map(|(k, v)| (*k, v.clone())).collect();
            for (key, input) in keys {
                if let Some(formula) = capability::formula_text(&input) {
                    let depth = capability::nesting_of(formula);
                    self.nesting.insert(key, depth);
                    *self.nesting_counts.entry(depth).or_default() += 1;
                }
            }
        }
        let file = &self.model.workbook;
        self.name_nesting = file
            .defined_names
            .iter()
            .map(|n| &n.formula)
            .chain(file.named_functions.iter().map(|n| &n.formula))
            .map(|s| capability::nesting_of(s.trim_start_matches('=')))
            .max()
            .unwrap_or(0);
        self.names = file
            .defined_names
            .iter()
            .filter(|n| n.sheet_id.is_none())
            .map(|n| (n.name.clone(), n.formula.clone()))
            .collect();
    }

    /// Applies M11 entries in order to a copy of this workbook and returns it.
    /// `recalc` false skips evaluation (simulation only).
    #[allow(clippy::type_complexity)]
    pub fn stage_entries(
        &self,
        entries: &[Value],
        clock_ms: i64,
        seed: u64,
        recalc: bool,
    ) -> Result<
        (
            Workbook,
            MutationDiff,
            Vec<Structural>,
            BTreeSet<(u32, i32, i32)>,
        ),
        String,
    > {
        let mut b = self.clone_book()?;
        b.m11 = true;
        let before_values = if recalc {
            self.values()?
        } else {
            Default::default()
        };
        let mut shifts: Vec<Shift> = Vec::new();
        let mut structurals = Vec::new();
        let mut written: BTreeSet<Key> = BTreeSet::new();
        let mut touched: BTreeSet<Key> = BTreeSet::new();
        {
            let _host = crate::HostScope::install(clock_ms, seed);
            for e in entries {
                b.entry(
                    e,
                    seed,
                    &mut shifts,
                    &mut structurals,
                    &mut written,
                    &mut touched,
                )?;
            }
        }
        b.rebuild_meta();
        b.lineage = OnceLock::new();
        b.handles = Mutex::new(None);
        if recalc {
            if M5 {
                let host = b.host(clock_ms, seed, b.tx_id + 1);
                recalc::recalculate(&mut b.model, &host);
            } else {
                let _host = crate::HostScope::install(clock_ms, seed);
                b.model.evaluate();
            }
        }
        b.tx_id += 1;
        for key in &written {
            b.last_tx.insert(*key, b.tx_id);
        }
        let (model, inputs) = (&b.model, &b.inputs);
        b.overrides
            .retain(|key| crate::integrity::is_literal(model, inputs, *key));
        let mut before = crate::lineage::Values::default();
        for (key, value) in before_values {
            let mut k = Some(key);
            for sh in &shifts {
                k = k.and_then(|k| remap(*sh, k));
            }
            if let Some(k) = k {
                before.insert(k, value);
            }
        }
        let after = if recalc {
            b.values()?
        } else {
            Default::default()
        };
        let diff = b.diff(before, after, &written);
        let touched = touched
            .into_iter()
            .filter(|k| (k.0 as usize) < b.ids.len())
            .map(|(s, r, c)| (b.ids[s as usize], r, c))
            .collect();
        Ok((b, diff, structurals, touched))
    }

    fn entry(
        &mut self,
        e: &Value,
        seed: u64,
        shifts: &mut Vec<Shift>,
        structurals: &mut Vec<Structural>,
        written: &mut BTreeSet<Key>,
        touched: &mut BTreeSet<Key>,
    ) -> Result<(), String> {
        let op = e.get("op").and_then(Value::as_str);
        match op {
            None => {
                let edit = self.resolve_reference(s(e, "ref")?)?.edit(s(e, "input")?)?;
                self.validate(std::slice::from_ref(&edit), seed)?;
                if let Edit::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } = edit
                {
                    let sheet = self.index(sheet_id).ok_or("MissingSheet")?;
                    self.model.set_user_input(sheet, row, col, input.clone())?;
                    self.record_input((sheet, row, col), &input);
                    written.insert((sheet, row, col));
                    touched.insert((sheet, row, col));
                }
            }
            Some("setFormat") => {
                let (sheet, top, left, bottom, right, extent) = {
                    let r = self.resolve_reference(s(e, "ref")?)?;
                    let a = r.area;
                    (a.sheet, a.top, a.left, a.bottom, a.right, r.extent)
                };
                if !matches!(extent, Extent::Fixed) {
                    return Err(structure("formatArea"));
                }
                let cells = (bottom - top + 1) as i64 * (right - left + 1) as i64;
                if cells > MAX_FORMAT_CELLS {
                    return Err("FormatAreaExceeded".into());
                }
                let format = s(e, "format")?;
                let fmt = if format.eq_ignore_ascii_case("general") {
                    "general"
                } else {
                    format
                };
                for row in top..=bottom {
                    for col in left..=right {
                        let mut style = self.model.get_style_for_cell(sheet, row, col)?;
                        style.num_fmt = fmt.to_string();
                        self.model.set_cell_style(sheet, row, col, &style)?;
                        touched.insert((sheet, row, col));
                    }
                }
            }
            Some(op @ ("insertRows" | "deleteRows" | "insertColumns" | "deleteColumns")) => {
                let rows = op.ends_with("Rows");
                let (sheet, top, left, bottom, right, extent) = {
                    let r = self.resolve_reference(s(e, "ref")?)?;
                    let a = r.area;
                    (a.sheet, a.top, a.left, a.bottom, a.right, r.extent)
                };
                let whole = if rows {
                    matches!(extent, Extent::WholeRows)
                } else {
                    matches!(extent, Extent::WholeColumns)
                };
                if !whole {
                    return Err(structure(if rows {
                        "notWholeRows"
                    } else {
                        "notWholeColumns"
                    }));
                }
                let (at, count) = if rows {
                    (top, bottom - top + 1)
                } else {
                    (left, right - left + 1)
                };
                let insert = op.starts_with("insert");
                if insert {
                    let limit = if rows { LAST_ROW } else { LAST_COLUMN } - count;
                    let off = self.model.workbook.worksheets[sheet as usize]
                        .sheet_data
                        .cells()
                        .any(|(r, c, cell)| {
                            !matches!(&*cell, Cell::EmptyCell { .. })
                                && if rows { r > limit } else { c > limit }
                        });
                    if off {
                        return Err(structure("dataOffSheet"));
                    }
                }
                let texts = self.formula_texts();
                let names: Vec<String> = self
                    .model
                    .workbook
                    .defined_names
                    .iter()
                    .map(|n| n.formula.clone())
                    .collect();
                let scratch = self.model.workbook.worksheets.len() as u32;
                let mut probes = Vec::new();
                if !names.is_empty() {
                    self.model
                        .insert_sheet("__ck_names__", scratch, Some(u32::MAX - 7))?;
                    for (i, f) in names.iter().enumerate() {
                        self.model
                            .set_user_input(scratch, i as i32 + 1, 1, format!("={f}"))?;
                        probes.push(
                            self.model
                                .get_cell_formula(scratch, i as i32 + 1, 1)
                                .ok()
                                .flatten(),
                        );
                    }
                }
                let result = match op {
                    "insertRows" => self.model.insert_rows(sheet, at, count),
                    "deleteRows" => self.model.delete_rows(sheet, at, count),
                    "insertColumns" => self.model.insert_columns(sheet, at, count),
                    _ => self.model.delete_columns(sheet, at, count),
                };
                if !names.is_empty() {
                    if result.is_ok() {
                        for (i, before) in probes.iter().enumerate() {
                            let now = self
                                .model
                                .get_cell_formula(scratch, i as i32 + 1, 1)
                                .ok()
                                .flatten();
                            let Some(now) = now.filter(|now| Some(now) != before.as_ref()) else {
                                continue;
                            };
                            self.model.workbook.defined_names[i].formula =
                                now.strip_prefix('=').unwrap_or(&now).to_string();
                        }
                    }
                    self.model.delete_sheet(scratch)?;
                }
                if let Err(message) = result {
                    return Err(structure(if message.contains("array") {
                        "splitsArray"
                    } else {
                        "dataOffSheet"
                    }));
                }
                let delta = if insert { count } else { -count };
                let shift = if rows {
                    Shift::Rows {
                        sheet,
                        at,
                        count: delta,
                    }
                } else {
                    Shift::Cols {
                        sheet,
                        at,
                        count: delta,
                    }
                };
                self.apply_shift(shift, written, touched);
                self.refresh_inputs(texts, &[shift]);
                shifts.push(shift);
                structurals.push(Structural {
                    op: match op {
                        "insertRows" => "insertRows",
                        "deleteRows" => "deleteRows",
                        "insertColumns" => "insertColumns",
                        _ => "deleteColumns",
                    },
                    sheet_id: self.ids[sheet as usize],
                    at,
                    count,
                });
            }
            Some("addSheet") => {
                let name = s(e, "name")?;
                if !valid_tab_name(name) {
                    return Err(structure("invalidSheetName"));
                }
                if self.tab_index(name).is_ok() {
                    return Err(structure("sheetExists"));
                }
                let len = self.model.workbook.worksheets.len() as u32;
                let index = match e.get("index").filter(|v| !v.is_null()) {
                    Some(v) => v.as_u64().ok_or("InvalidRequest")? as u32,
                    None => len,
                };
                if index > len {
                    return Err(structure("invalidIndex"));
                }
                let id = match e.get("id").filter(|v| !v.is_null()) {
                    Some(v) => {
                        let id = v.as_u64().ok_or("InvalidRequest")?;
                        if !(1..=65535).contains(&id) {
                            return Err("InvalidRequest".into());
                        }
                        let id = id as u32;
                        if self.ids.contains(&id) {
                            return Err(structure("sheetIdTaken"));
                        }
                        id
                    }
                    None => self.max_sheet_id + 1,
                };
                let texts = self.formula_texts();
                self.model
                    .insert_sheet(name, index, Some(id))
                    .map_err(|_| structure("invalidSheetName"))?;
                self.max_sheet_id = self.max_sheet_id.max(id);
                let shift = Shift::AddSheet { index };
                self.apply_shift(shift, written, touched);
                self.ids = self
                    .model
                    .workbook
                    .worksheets
                    .iter()
                    .map(|w| w.sheet_id)
                    .collect();
                self.refresh_inputs(texts, &[shift]);
                shifts.push(shift);
                structurals.push(Structural {
                    op: "addSheet",
                    sheet_id: id,
                    at: 0,
                    count: 0,
                });
            }
            Some("renameSheet") => {
                let index = self.tab_index(s(e, "sheet")?)?;
                let name = s(e, "name")?;
                if !valid_tab_name(name) {
                    return Err(structure("invalidSheetName"));
                }
                if let Ok(other) = self.tab_index(name) {
                    if other != index {
                        return Err(structure("sheetExists"));
                    }
                }
                let old_name = self.model.workbook.worksheets[index as usize].name.clone();
                let texts = self.formula_texts();
                self.model
                    .rename_sheet_by_index(index, name)
                    .map_err(|_| structure("invalidSheetName"))?;
                self.rename_gone_sheet(&old_name, name);
                self.refresh_inputs(texts, &[]);
            }
            Some("deleteSheet") => {
                let index = self.tab_index(s(e, "sheet")?)?;
                if self.model.workbook.worksheets.len() == 1 {
                    return Err(structure("lastSheet"));
                }
                let id = self.ids[index as usize];
                let old_name = self.model.workbook.worksheets[index as usize].name.clone();
                let texts = self.formula_texts();
                self.model
                    .workbook
                    .defined_names
                    .retain(|n| n.sheet_id != Some(id));
                // Excel's form: every reference to the tab becomes `#REF!A5`, and stays so
                // when a tab of the same name comes back. `#REF` is the deleted sheet's name.
                if self.tab_index(DELETED_SHEET).is_err() {
                    self.model
                        .rename_sheet_by_index(index, DELETED_SHEET)
                        .map_err(|_| structure("invalidSheetName"))?;
                    self.rename_gone_sheet(&old_name, DELETED_SHEET);
                }
                self.model
                    .delete_sheet(index)
                    .map_err(|_| structure("lastSheet"))?;
                let shift = Shift::DelSheet { index };
                self.apply_shift(shift, written, touched);
                self.ids = self
                    .model
                    .workbook
                    .worksheets
                    .iter()
                    .map(|w| w.sheet_id)
                    .collect();
                self.refresh_inputs(texts, &[shift]);
                shifts.push(shift);
                structurals.push(Structural {
                    op: "deleteSheet",
                    sheet_id: id,
                    at: 0,
                    count: 0,
                });
            }
            Some("moveSheet") => {
                let index = self.tab_index(s(e, "sheet")?)?;
                let to = e["index"].as_u64().ok_or("InvalidRequest")? as u32;
                if to as usize >= self.model.workbook.worksheets.len() {
                    return Err(structure("invalidIndex"));
                }
                self.model
                    .move_sheet(index, to)
                    .map_err(|_| structure("invalidIndex"))?;
                let shift = Shift::Move { from: index, to };
                self.apply_shift(shift, written, touched);
                self.ids = self
                    .model
                    .workbook
                    .worksheets
                    .iter()
                    .map(|w| w.sheet_id)
                    .collect();
                shifts.push(shift);
            }
            Some("defineName") => {
                let name = s(e, "name")?;
                let scope = match &e["scope"] {
                    Value::Null => None,
                    Value::String(tab) => Some(self.tab_index(tab)?),
                    _ => return Err("InvalidRequest".into()),
                };
                let definition = s(e, "definition")?;
                let body = definition.strip_prefix('=').unwrap_or(definition);
                if M5 {
                    capability::admit(body, || format!("the definition of {name}")).map_err(
                        |m| {
                            if m.starts_with("FormulaNestingExceeded") {
                                "FormulaNestingExceeded".to_string()
                            } else {
                                structure("invalidDefinition")
                            }
                        },
                    )?;
                }
                let sheet_id = scope.map(|i| self.ids[i as usize]);
                let upper = name.to_uppercase();
                let exists = self
                    .model
                    .workbook
                    .defined_names
                    .iter()
                    .any(|n| n.name.to_uppercase() == upper && n.sheet_id == sheet_id);
                let mut entry = DefinedNameEntry::new(name, body);
                entry.scope = scope;
                let result = if exists {
                    let old = self
                        .model
                        .workbook
                        .defined_names
                        .iter()
                        .find(|n| n.name.to_uppercase() == upper && n.sheet_id == sheet_id)
                        .map(|n| n.name.clone())
                        .unwrap_or_default();
                    self.model.update_defined_name(&old, scope, entry)
                } else {
                    self.model.new_defined_name(entry)
                };
                result.map_err(|m| {
                    if m.starts_with("Name:") {
                        structure("invalidName")
                    } else {
                        structure("invalidDefinition")
                    }
                })?;
            }
            Some("deleteName") => {
                let name = s(e, "name")?;
                let scope = match &e["scope"] {
                    Value::Null => None,
                    Value::String(tab) => Some(self.tab_index(tab)?),
                    _ => return Err("InvalidRequest".into()),
                };
                self.model
                    .delete_defined_name(name, scope)
                    .map_err(|_| "MissingName".to_string())?;
            }
            Some("setTimeZone") => {
                let tz = s(e, "timeZone")?;
                if !valid_time_zone(tz) {
                    return Err(structure("invalidTimeZone"));
                }
                self.model.set_timezone(tz)?;
            }
            Some(_) => return Err("InvalidRequest".into()),
        }
        Ok(())
    }

    /// The edit list that turns this workbook into `target` (inputs, formats,
    /// tabs, names), using `hints` (inverse structural ops) first. `None` when
    /// it would exceed `cap`.
    pub fn transition(
        &self,
        target: &Workbook,
        hints: &[Structural],
        cap: Option<usize>,
    ) -> Result<Option<Vec<Value>>, String> {
        let tgt = target.sheet_catalog();
        let mut cur = self.sheet_catalog();
        let mut tabs: Vec<Value> = Vec::new();
        let find = |list: &Vec<(u32, String)>, id: u32| list.iter().position(|(i, _)| *i == id);
        for i in 0..cur.len() {
            let (id, name) = cur[i].clone();
            let tname = tgt.iter().find(|(t, _)| *t == id).map(|(_, n)| n.clone());
            if tname.as_deref() != Some(name.as_str())
                && tgt
                    .iter()
                    .any(|(t, n)| *t != id && n.to_uppercase() == name.to_uppercase())
            {
                let tmp = format!("~ck{id}");
                tabs.push(json!({"op": "renameSheet", "sheet": name, "name": tmp}));
                cur[i].1 = tmp;
            }
        }
        for (pos, (id, name)) in tgt.iter().enumerate() {
            if find(&cur, *id).is_none() {
                let index = pos.min(cur.len());
                tabs.push(json!({"op": "addSheet", "name": name, "index": index, "id": id}));
                cur.insert(index, (*id, name.clone()));
            }
        }
        for (id, name) in cur.clone() {
            if find(&tgt, id).is_none() {
                tabs.push(json!({"op": "deleteSheet", "sheet": name}));
                cur.retain(|(i, _)| *i != id);
            }
        }
        for i in 0..cur.len() {
            let (id, name) = cur[i].clone();
            let tname = &tgt[find(&tgt, id).unwrap()].1;
            if *tname != name {
                tabs.push(json!({"op": "renameSheet", "sheet": name, "name": tname}));
                cur[i].1 = tname.clone();
            }
        }
        for (i, (id, _)) in tgt.iter().enumerate() {
            let p = find(&cur, *id).unwrap();
            if p != i {
                let item = cur.remove(p);
                tabs.push(json!({"op": "moveSheet", "sheet": item.1, "index": i}));
                cur.insert(i, item);
            }
        }
        let mut structure: Vec<Value> = Vec::new();
        for h in hints.iter().rev() {
            let in_both = find(&cur, h.sheet_id).is_some() && self.ids.contains(&h.sheet_id);
            if !in_both {
                continue;
            }
            let name = &cur[find(&cur, h.sheet_id).unwrap()].1;
            let (a, b) = (h.at, h.at + h.count - 1);
            let entry = match h.op {
                "insertRows" => {
                    json!({"op": "deleteRows", "ref": format!("{}!{a}:{b}", quoted(name))})
                }
                "deleteRows" => {
                    json!({"op": "insertRows", "ref": format!("{}!{a}:{b}", quoted(name))})
                }
                "insertColumns" | "deleteColumns" => {
                    let col = |c: i32| number_to_column(c).unwrap_or_default();
                    let op = if h.op == "insertColumns" {
                        "deleteColumns"
                    } else {
                        "insertColumns"
                    };
                    json!({"op": op, "ref": format!("{}!{}:{}", quoted(name), col(a), col(b))})
                }
                _ => continue,
            };
            structure.push(entry);
        }
        let mut first: Vec<Value> = tabs
            .iter()
            .cloned()
            .chain(structure.iter().cloned())
            .collect();
        let sim = match self.stage_entries(&first, 0, 0, false) {
            Ok(r) => r.0,
            Err(_) => {
                first = tabs.clone();
                self.stage_entries(&first, 0, 0, false)?.0
            }
        };
        // names
        let have = sim.name_map();
        let want = target.name_map();
        let tab_name = |book: &Workbook, id: Option<u32>| -> Value {
            match id {
                None => Value::Null,
                Some(id) => book
                    .sheet_catalog()
                    .into_iter()
                    .find(|(i, _)| *i == id)
                    .map(|(_, n)| Value::String(n))
                    .unwrap_or(Value::Null),
            }
        };
        let mut names = Vec::new();
        for (key, (name, _)) in &have {
            if !want.contains_key(key) {
                names.push(
                    json!({"op": "deleteName", "name": name, "scope": tab_name(&sim, key.1)}),
                );
            }
        }
        for (key, (name, formula)) in &want {
            if have.get(key).map(|(n, f)| (n, f)) != Some((name, formula)) {
                names.push(json!({"op": "defineName", "name": name, "scope": tab_name(&sim, key.1), "definition": formula}));
            }
        }
        let sim = if names.is_empty() {
            sim
        } else {
            sim.stage_entries(&names, 0, 0, false)?.0
        };
        // cells
        let catalog: BTreeMap<u32, String> = sim.sheet_catalog().into_iter().collect();
        let have = sim.input_map();
        let want = target.input_map();
        let mut clears = Vec::new();
        let mut writes = Vec::new();
        let keys: BTreeSet<_> = have.keys().chain(want.keys()).copied().collect();
        for key in keys {
            let (a, b) = (have.get(&key), want.get(&key));
            if a != b {
                let Some(tab) = catalog.get(&key.0) else {
                    continue;
                };
                let entry = json!({"ref": canonical(tab, key.1, key.2), "input": b.cloned().unwrap_or_default()});
                if b.is_none() {
                    clears.push(entry)
                } else {
                    writes.push(entry)
                }
            }
        }
        let cells: Vec<Value> = clears.into_iter().chain(writes).collect();
        let sim = if cells.is_empty() {
            sim
        } else {
            sim.stage_entries(&cells, 0, 0, false)?.0
        };
        // formats
        let have = sim.format_map();
        let want = target.format_map();
        let mut formats = Vec::new();
        let keys: BTreeSet<_> = have.keys().chain(want.keys()).copied().collect();
        for key in keys {
            let (a, b) = (have.get(&key), want.get(&key));
            if a != b {
                let Some(tab) = catalog.get(&key.0) else {
                    continue;
                };
                formats.push(
                    json!({"op": "setFormat", "ref": canonical(tab, key.1, key.2),
                    "format": b.map(|f| format_name(f)).unwrap_or_else(|| "General".into())}),
                );
            }
        }
        let mut all: Vec<Value> = first
            .into_iter()
            .chain(names)
            .chain(cells)
            .chain(formats)
            .collect();
        if self.time_zone() != target.time_zone() {
            all.push(json!({"op": "setTimeZone", "timeZone": target.time_zone()}));
        }
        Ok(match cap {
            Some(cap) if all.len() > cap => None,
            _ => Some(all),
        })
    }
}

impl Workbook {
    /// The largest sheet ID this workbook has ever used.
    pub fn max_sheet_id(&self) -> u32 {
        self.max_sheet_id
    }

    /// Moves this workbook onto `model`, the workbook of an M11 checkpoint
    /// (tabs, names and formats included), with the checkpoint's inputs,
    /// provenance and head, recalculated with the head's clock and seed, or
    /// (without `evaluate`) keeping the values the checkpoint's file carries.
    pub fn resume_model(
        &mut self,
        model: Model<'static>,
        max_sheet_id: u32,
        checkpoint: &str,
        evaluate: bool,
    ) -> Result<(u64, i64, u64), String> {
        let inner: crate::snapshot::Checkpoint =
            serde_json::from_str(checkpoint).map_err(|e| e.to_string())?;
        self.model = model;
        self.ids = self
            .model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.sheet_id)
            .collect();
        self.max_sheet_id = max_sheet_id.max(self.ids.iter().copied().max().unwrap_or(0));
        self.m11 = true;
        let key = |b: &Workbook, s: u32, r: i32, c: i32| -> Result<Key, String> {
            Ok((b.index(s).ok_or("checkpoint: unknown sheet")?, r, c))
        };
        let mut inputs = BTreeMap::new();
        for (s, r, c, input) in inner.inputs {
            inputs.insert(key(self, s, r, c)?, std::sync::Arc::from(input.as_str()));
        }
        self.inputs = inputs;
        let mut last_tx = crate::lineage::FxMap::default();
        for (s, r, c, tx) in inner.last_tx {
            last_tx.insert(key(self, s, r, c)?, tx);
        }
        self.last_tx = last_tx;
        let mut overrides = BTreeSet::new();
        for (s, r, c) in inner.overrides {
            overrides.insert(key(self, s, r, c)?);
        }
        self.overrides = overrides;
        self.tx_id = inner.tx_id;
        self.rebuild_meta();
        self.lineage = OnceLock::new();
        self.handles = Mutex::new(None);
        if evaluate {
            self.settle(inner.clock_ms, inner.seed);
        }
        Ok((self.tx_id, inner.clock_ms, inner.seed))
    }
}

impl Workbook {
    /// The effective input of one cell, by sheet ID.
    pub fn effective_input(&self, (id, r, c): (u32, i32, i32)) -> Option<String> {
        let sheet = self.index(id)?;
        if let Some(input) = self.inputs.get(&(sheet, r, c)) {
            return (!input.is_empty()).then(|| input.to_string());
        }
        let ws = &self.model.workbook.worksheets[sheet as usize];
        let cell = ws.cell(r, c)?;
        let mut probe = None;
        let mut string_quotes = BTreeMap::new();
        self.synthesized_cell_input(sheet, r, c, &cell, &mut probe, &mut string_quotes)
    }

    /// The non-General format of one cell, by sheet ID.
    pub fn cell_format(&self, (id, r, c): (u32, i32, i32)) -> Option<String> {
        let sheet = self.index(id)?;
        self.model
            .get_style_for_cell(sheet, r, c)
            .ok()
            .map(|s| s.num_fmt)
            .filter(|f| !f.eq_ignore_ascii_case("general"))
    }

    /// The transition restricted to the inputs and formats of `keys` (same tabs).
    pub fn transition_cells(
        &self,
        target: &Workbook,
        keys: &BTreeSet<(u32, i32, i32)>,
        cap: Option<usize>,
    ) -> Result<Option<Vec<Value>>, String> {
        let catalog: BTreeMap<u32, String> = self.sheet_catalog().into_iter().collect();
        let mut clears = Vec::new();
        let mut writes = Vec::new();
        for key in keys {
            let (a, b) = (self.effective_input(*key), target.effective_input(*key));
            if a != b {
                let Some(tab) = catalog.get(&key.0) else {
                    continue;
                };
                let entry = json!({"ref": canonical(tab, key.1, key.2), "input": b.clone().unwrap_or_default()});
                if b.is_none() {
                    clears.push(entry)
                } else {
                    writes.push(entry)
                }
            }
        }
        let cells: Vec<Value> = clears.into_iter().chain(writes).collect();
        let staged;
        let sim = if cells.is_empty() {
            self
        } else {
            staged = self.stage_entries(&cells, 0, 0, false)?.0;
            &staged
        };
        let mut formats = Vec::new();
        for key in keys {
            let (a, b) = (sim.cell_format(*key), target.cell_format(*key));
            if a != b {
                let Some(tab) = catalog.get(&key.0) else {
                    continue;
                };
                formats.push(
                    json!({"op": "setFormat", "ref": canonical(tab, key.1, key.2),
                    "format": b.map(|f| format_name(&f)).unwrap_or_else(|| "General".into())}),
                );
            }
        }
        let all: Vec<Value> = cells.into_iter().chain(formats).collect();
        Ok(match cap {
            Some(cap) if all.len() > cap => None,
            _ => Some(all),
        })
    }
}

/// M12 §9: a zone or link name of the engine's tz database, spelled exactly
/// as there, or `UTC`.
pub fn valid_time_zone(tz: &str) -> bool {
    tz == "UTC" || engine_base::get_all_timezones().iter().any(|z| z == tz)
}

/// M12: limit counts, time zones, forks and lazily replayed transactions.
impl Workbook {
    pub fn time_zone(&self) -> &str {
        &self.model.workbook.settings.tz
    }

    /// Moves a loaded workbook to the zone `tz` and recalculates it as its
    /// head ran, with `clock_ms` and `seed`.
    pub fn set_time_zone(&mut self, tz: &str, clock_ms: i64, seed: u64) -> Result<(), String> {
        if !valid_time_zone(tz) {
            return Err("InvalidTimeZone".into());
        }
        {
            let _host = crate::HostScope::install(clock_ms, seed);
            self.model.set_timezone(tz)?;
        }
        self.settle(clock_ms, seed);
        Ok(())
    }

    /// Every populated cell (M12 §7) by sheet ID, and whether it holds a
    /// formula: a stored input or a format other than General. A spill child
    /// counts only by a format of its own (neither General nor its anchor's).
    pub fn populated(&self) -> Vec<((u32, i32, i32), bool)> {
        let mut out = Vec::new();
        for (index, ws) in self.model.workbook.worksheets.iter().enumerate() {
            for (row, col, cell) in ws.sheet_data.cells() {
                let (yes, formula) = self.populated_cell(index as u32, row, col, &cell);
                if yes {
                    out.push(((ws.sheet_id, row, col), formula));
                }
            }
        }
        out
    }

    /// Whether a stored cell counts as populated, and whether it is a formula.
    fn populated_cell(&self, index: u32, row: i32, col: i32, cell: &Cell) -> (bool, bool) {
        let format = |row: i32, col: i32| {
            self.model
                .get_style_for_cell(index, row, col)
                .map(|s| format_name(&s.num_fmt))
                .unwrap_or_default()
        };
        match cell {
            Cell::CellFormula { .. } | Cell::ArrayFormula { .. } => (true, true),
            Cell::EmptyCell { .. } => (format(row, col) != "General", false),
            Cell::SpillCell { a, .. } => {
                let own = format(row, col);
                (own != "General" && own != format(a.0, a.1), false)
            }
            _ => (true, false),
        }
    }

    /// `(populated cells, formula cells, tabs)` (M12 §7).
    pub fn limit_counts(&self) -> (usize, usize, usize) {
        let cells = self.populated();
        let formulas = cells.iter().filter(|c| c.1).count();
        (cells.len(), formulas, self.ids.len())
    }

    /// One cell's part in `limit_counts`, by sheet ID: whether it is populated
    /// and whether it is a formula, or `None` when it belongs to an array other
    /// than a 1x1 dynamic one (its count then depends on other cells).
    pub fn limit_count_at(&self, (id, r, c): (u32, i32, i32)) -> Option<(bool, bool)> {
        let Some(index) = self.index(id) else {
            return Some((false, false));
        };
        let cell = self.model.workbook.worksheets[index as usize].cell(r, c);
        match cell.as_deref() {
            None => Some((false, false)),
            Some(Cell::SpillCell { .. }) => None,
            Some(Cell::ArrayFormula { r, kind, .. }) if *r != (1, 1) || !matches!(kind, ArrayKind::Dynamic) => None,
            Some(cell) => Some(self.populated_cell(index, r, c, cell)),
        }
    }

    /// Whether no row or column of any sheet carries a number format: then a
    /// cell an evaluation clears counts as unpopulated, wherever it is.
    pub fn plain_row_column_formats(&self) -> bool {
        let styles = &self.model.workbook.styles;
        let general = |style: i32| {
            styles
                .cell_xfs
                .get(style as usize)
                .is_some_and(|xf| format_name(&get_num_fmt(xf.num_fmt_id, &styles.num_fmts)) == "General")
        };
        self.model.workbook.worksheets.iter().all(|ws| {
            ws.rows.iter().all(|row| !row.custom_format || general(row.s))
                && ws.cols.iter().all(|col| col.style.is_none_or(general))
        })
    }

    /// The spill shape (rows, columns) of every dynamic anchor larger than 1x1,
    /// by sheet ID, as the last evaluation left them, skipping the cells in
    /// `skip`; and how many anchors were read. Valid only right after an
    /// evaluation, whose survey found exactly the anchors in `anchor_order`.
    pub fn spill_shapes(&self, skip: &BTreeSet<(u32, i32, i32)>) -> (BTreeMap<(u32, i32, i32), (i32, i32)>, usize) {
        let (mut out, mut read) = (BTreeMap::new(), 0);
        for anchor in self.model.anchor_order() {
            let key = (self.ids[anchor.sheet as usize], anchor.row, anchor.column);
            if skip.contains(&key) {
                continue;
            }
            read += 1;
            let ws = &self.model.workbook.worksheets[anchor.sheet as usize];
            if let Some(Cell::ArrayFormula { r, kind: ArrayKind::Dynamic, .. }) = ws.cell(anchor.row, anchor.column).as_deref() {
                if *r != (1, 1) {
                    out.insert(key, (r.1, r.0));
                }
            }
        }
        (out, read)
    }

    /// A fork's load (M12 §2): this workbook, resumed from the source's
    /// checkpoint, without history, as transaction 0 recalculated with the
    /// load's clock and seed.
    pub fn into_fork(mut self, clock_ms: i64, seed: u64) -> Workbook {
        self.tx_id = 0;
        self.last_tx = Default::default();
        self.overrides = BTreeSet::new();
        self.max_sheet_id = self.ids.iter().copied().max().unwrap_or(0);
        self.settle(clock_ms, seed);
        self
    }

    /// Replays a committed cell transaction without evaluating; `settle`
    /// evaluates once after the last one.
    pub fn replay_lazily(&mut self, ops: Vec<Edit>, clock_ms: i64, seed: u64) -> Result<(), String> {
        self.apply_ops(ops, clock_ms, seed, false).map(|_| ())
    }

    /// Recalculates the whole workbook as its head transaction ran.
    pub fn settle(&mut self, clock_ms: i64, seed: u64) {
        self.lineage = OnceLock::new();
        self.handles = Mutex::new(None);
        if M5 {
            let host = self.host(clock_ms, seed, self.tx_id);
            recalc::recalculate(&mut self.model, &host);
        } else {
            let _host = crate::HostScope::install(clock_ms, seed);
            self.model.evaluate();
        }
    }

    /// Validates a cell batch before any of it applies.
    pub fn check_ops(&self, ops: &[Edit], seed: u64) -> Result<(), String> {
        self.validate(ops, seed)
    }

    /// The state of one cell by sheet ID (empty on an unknown tab).
    pub fn state_at(&self, (id, r, c): (u32, i32, i32)) -> CellState {
        self.index(id)
            .map(|i| self.cell_state(i, r, c))
            .unwrap_or_else(CellState::empty)
    }
}

fn rename_gone_in_node(node: &mut Node, old_upper: &str, new_name: &str) -> bool {
    match node {
        Node::WrongReferenceKind {
            sheet_name: Some(sheet),
            row: 0,
            column: 0,
            absolute_row: true,
            absolute_column: true,
        } if sheet.to_uppercase() == old_upper => {
            *sheet = new_name.to_owned();
            true
        }
        Node::OpRangeKind { left, right }
        | Node::OpIntersectKind { left, right }
        | Node::OpConcatenateKind { left, right }
        | Node::OpSumKind { left, right, .. }
        | Node::OpProductKind { left, right, .. }
        | Node::OpPowerKind { left, right }
        | Node::CompareKind { left, right, .. } => {
            let a = rename_gone_in_node(left, old_upper, new_name);
            let b = rename_gone_in_node(right, old_upper, new_name);
            a || b
        }
        Node::OpUnionKind(areas) => {
            let mut changed = false;
            for area in areas {
                changed |= rename_gone_in_node(area, old_upper, new_name);
            }
            changed
        }
        Node::FunctionKind { args, .. } | Node::NamedFunctionKind { args, .. } => {
            let mut changed = false;
            for arg in args {
                changed |= rename_gone_in_node(arg, old_upper, new_name);
            }
            changed
        }
        Node::UnaryKind { right, .. } => rename_gone_in_node(right, old_upper, new_name),
        Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
            rename_gone_in_node(child, old_upper, new_name)
        }
        Node::LambdaDefKind { body, .. } => rename_gone_in_node(body, old_upper, new_name),
        Node::LambdaCallKind { lambda, args } => {
            let mut changed = rename_gone_in_node(lambda, old_upper, new_name);
            for arg in args {
                changed |= rename_gone_in_node(arg, old_upper, new_name);
            }
            changed
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session::Definition;
    use engine_base::expressions::token::Error;

    fn imported_literals_workbook() -> Workbook {
        let mut base = Model::new_empty("Book1", LOCALE, TIMEZONE, LANGUAGE).unwrap();
        let plain_style = 0;
        base.set_user_input(0, 20, 1, "'x".to_string()).unwrap();
        let quoted_style = base.get_cell_style_index(0, 20, 1).unwrap();
        let mut iso_date_style = base.get_style_for_cell(0, 1, 1).unwrap();
        iso_date_style.num_fmt = "yyyy-mm-dd".to_string();
        base.set_cell_style(0, 20, 2, &iso_date_style).unwrap();
        let iso_date_idx = base.get_cell_style_index(0, 20, 2).unwrap();

        let mut dmy_date_style = base.get_style_for_cell(0, 1, 1).unwrap();
        dmy_date_style.num_fmt = "dd/mm/yyyy".to_string();
        base.set_cell_style(0, 20, 3, &dmy_date_style).unwrap();
        let dmy_date_idx = base.get_cell_style_index(0, 20, 3).unwrap();

        base.workbook.worksheets[0].sheet_data = Default::default();
        let mut push_str = |row: i32, text: &str, style: i32| {
            let si = base.workbook.shared_strings.len() as i32;
            base.workbook.shared_strings.push(text.to_string());
            base.workbook.worksheets[0]
                .sheet_data
                .set_cell(row, 1, Cell::SharedString { si, s: style });
        };
        push_str(1, "00123", plain_style);
        push_str(2, "TRUE", plain_style);
        push_str(3, "#N/A", plain_style);
        push_str(4, "=not_a_formula", plain_style);
        push_str(5, "=1+", plain_style);
        push_str(6, "+foo", plain_style);
        push_str(7, "2026-03-05", plain_style);
        push_str(8, "hello", plain_style);
        push_str(9, "hello", quoted_style);
        push_str(10, "", plain_style);
        push_str(11, "'leading", plain_style);

        base.workbook.worksheets[0]
            .sheet_data
            .set_cell(12, 1, Cell::NumberCell { v: 46082.75, s: iso_date_idx });
        base.workbook.worksheets[0]
            .sheet_data
            .set_cell(13, 1, Cell::NumberCell { v: 46082.75, s: dmy_date_idx });
        base.workbook.worksheets[0]
            .sheet_data
            .set_cell(14, 1, Cell::BooleanCell { v: false, s: plain_style });
        base.workbook.worksheets[0]
            .sheet_data
            .set_cell(15, 1, Cell::ErrorCell { ei: Error::NA, s: plain_style });

        Workbook::from_import(base.workbook, 0, 0).unwrap()
    }

    #[test]
    fn imported_literals_and_date_numbers_round_trip_across_undo_and_revert() {
        let imported = imported_literals_workbook();
        let initial_grid = imported.grid();

        assert_eq!(imported.effective_input((1, 1, 1)).as_deref(), Some("'00123"));
        assert_eq!(imported.effective_input((1, 2, 1)).as_deref(), Some("'TRUE"));
        assert_eq!(imported.effective_input((1, 3, 1)).as_deref(), Some("'#N/A"));
        assert_eq!(imported.effective_input((1, 4, 1)).as_deref(), Some("'=not_a_formula"));
        assert_eq!(imported.effective_input((1, 5, 1)).as_deref(), Some("'=1+"));
        assert_eq!(imported.effective_input((1, 6, 1)).as_deref(), Some("'+foo"));
        assert_eq!(imported.effective_input((1, 7, 1)).as_deref(), Some("'2026-03-05"));
        assert_eq!(imported.effective_input((1, 8, 1)).as_deref(), Some("hello"));
        assert_eq!(imported.effective_input((1, 9, 1)).as_deref(), Some("'hello"));
        assert_eq!(imported.effective_input((1, 10, 1)).as_deref(), Some("'"));
        assert_eq!(imported.effective_input((1, 11, 1)).as_deref(), Some("''leading"));
        assert_eq!(imported.effective_input((1, 12, 1)).as_deref(), Some("46082.75"));
        assert_eq!(imported.effective_input((1, 13, 1)).as_deref(), Some("46082.75"));
        assert_eq!(imported.effective_input((1, 14, 1)).as_deref(), Some("FALSE"));
        assert_eq!(imported.effective_input((1, 15, 1)).as_deref(), Some("#N/A"));

        // Overwrite every cell (plus a structural delete), then compute both
        // cell-level undo (`transition_cells`) and full version restore (`transition`).
        let overwrite: Vec<Value> = (1..=15)
            .map(|r| json!({"ref": format!("A{r}"), "input": "overwritten"}))
            .collect();
        let (edited, _, _, touched) = imported.stage_entries(&overwrite, 0, 0, true).unwrap();
        let cell_undo = edited
            .transition_cells(&imported, &touched, Some(500))
            .unwrap()
            .unwrap();
        let (undone_cells, ..) = edited.stage_entries(&cell_undo, 0, 0, true).unwrap();
        assert_eq!(undone_cells.grid(), initial_grid);
        assert!(
            !undone_cells.model.get_style_for_cell(0, 8, 1).unwrap().quote_prefix,
            "ordinary imported strings without quote_prefix must keep quote_prefix = false"
        );
        assert!(
            undone_cells.model.get_style_for_cell(0, 9, 1).unwrap().quote_prefix,
            "imported strings with quote_prefix = true must keep quote_prefix = true"
        );
        assert_eq!(undone_cells.cell_value(0, 12, 1).unwrap(), CellValue::Number(46082.75));
        assert_eq!(undone_cells.cell_value(0, 13, 1).unwrap(), CellValue::Number(46082.75));

        let structural_edits = vec![
            json!({"op": "deleteRows", "ref": "1:5"}),
            json!({"ref": "A7", "input": "99%"}),
            json!({"ref": "A8", "input": "0"}),
        ];
        let (mutated, _, structurals, _) =
            imported.stage_entries(&structural_edits, 0, 0, true).unwrap();
        let previous = mutated
            .transition(&imported, &structurals, Some(500))
            .unwrap()
            .unwrap();
        let (undone_struct, ..) = mutated.stage_entries(&previous, 0, 0, true).unwrap();
        assert_eq!(undone_struct.grid(), initial_grid);

        let revert_entries = mutated.transition(&imported, &[], None).unwrap().unwrap();
        let (reverted, ..) = mutated.stage_entries(&revert_entries, 0, 0, true).unwrap();
        assert_eq!(reverted.grid(), initial_grid);
        assert!(!reverted.model.get_style_for_cell(0, 8, 1).unwrap().quote_prefix);
        assert!(reverted.model.get_style_for_cell(0, 9, 1).unwrap().quote_prefix);
    }

    #[test]
    fn sheet_scoped_defined_name_ref_serialization_across_rename_and_delete_columns() {
        let book = Workbook::new().unwrap();
        // Order 1 (M11 seed 1348765823695512457): addSheet "Q Sales 1", define sheet-scoped
        // names on F18 / F18:F23, renameSheet to "Plan 2", then deleteColumns 'Plan 2'!F:G.
        let setup = vec![
            json!({"op": "addSheet", "name": "Q Sales 1", "index": 0}),
            json!({"op": "defineName", "name": "nm_block1", "scope": "Q Sales 1", "definition": "='Q Sales 1'!$F$18:$F$23"}),
            json!({"op": "defineName", "name": "nm_base4", "scope": "Q Sales 1", "definition": "='Q Sales 1'!$F$18"}),
            json!({"op": "defineName", "name": "nm_cap2", "scope": null, "definition": "='Q Sales 1'!$B$12:$C$13"}),
            json!({"ref": "'Sheet1'!A1", "input": "='Q Sales 1'!nm_base4"}),
        ];
        let (after_setup, ..) = book.stage_entries(&setup, 0, 0, true).unwrap();
        let ops = vec![
            json!({"op": "renameSheet", "sheet": "Q Sales 1", "name": "Plan 2"}),
            json!({"op": "deleteColumns", "ref": "'Plan 2'!F:G"}),
        ];
        let (after_ops, _, structurals, _) = after_setup.stage_entries(&ops, 0, 0, true).unwrap();
        let defs: BTreeMap<(String, Option<u32>), String> = after_ops
            .session_names()
            .map(|n| {
                let Definition::Formula(f) = n.definition else {
                    panic!("expected formula definition");
                };
                ((n.name.to_string(), n.scope), f.to_string())
            })
            .collect();
        assert_eq!(defs.get(&("nm_base4".into(), Some(2))).map(String::as_str), Some("'Plan 2'!#REF!"));
        assert_eq!(defs.get(&("nm_block1".into(), Some(2))).map(String::as_str), Some("'Plan 2'!#REF!"));
        assert_eq!(defs.get(&("nm_cap2".into(), None)).map(String::as_str), Some("'Plan 2'!$B$12:$C$13"));
        assert_eq!(after_ops.cell_value(1, 1, 1).unwrap(), CellValue::Error("#REF!".into()));

        // Undo restores the pre-rename/delete definitions and values.
        let previous = after_ops
            .transition(&after_setup, &structurals, Some(500))
            .unwrap()
            .unwrap();
        let (restored, ..) = after_ops.stage_entries(&previous, 0, 0, true).unwrap();
        assert_eq!(restored.sheet_catalog(), after_setup.sheet_catalog());
        assert_eq!(restored.grid(), after_setup.grid());

        // Order 2: deleteColumns 'Q Sales 1'!F:G first (producing 'Q Sales 1'!#REF!),
        // then renameSheet "Q Sales 1" -> "Plan 2", then deleteSheet "Plan 2".
        let setup_wb = vec![
            json!({"op": "addSheet", "name": "Q Sales 1", "index": 0}),
            json!({"op": "defineName", "name": "nm_local", "scope": "Q Sales 1", "definition": "='Q Sales 1'!$F$18"}),
            json!({"op": "defineName", "name": "nm_global", "scope": null, "definition": "='Q Sales 1'!$F$18"}),
            json!({"ref": "'Sheet1'!A1", "input": "='Q Sales 1'!F18"}),
        ];
        let (b1, ..) = book.stage_entries(&setup_wb, 0, 0, true).unwrap();
        let (b2, ..) = b1
            .stage_entries(
                &[
                    json!({"op": "deleteColumns", "ref": "'Q Sales 1'!F:G"}),
                    json!({"op": "renameSheet", "sheet": "Q Sales 1", "name": "Plan 2"}),
                ],
                0,
                0,
                true,
            )
            .unwrap();
        let defs2: BTreeMap<(String, Option<u32>), String> = b2
            .session_names()
            .map(|n| {
                let Definition::Formula(f) = n.definition else {
                    panic!("expected formula definition");
                };
                ((n.name.to_string(), n.scope), f.to_string())
            })
            .collect();
        assert_eq!(defs2.get(&("nm_local".into(), Some(2))).map(String::as_str), Some("'Plan 2'!#REF!"));
        assert_eq!(defs2.get(&("nm_global".into(), None)).map(String::as_str), Some("'Plan 2'!#REF!"));
        assert_eq!(b2.model.get_cell_formula(1, 1, 1).unwrap().as_deref(), Some("='Plan 2'!#REF!"));

        let (b3, ..) = b2
            .stage_entries(&[json!({"op": "deleteSheet", "sheet": "Plan 2"})], 0, 0, true)
            .unwrap();
        let defs3: BTreeMap<(String, Option<u32>), String> = b3
            .session_names()
            .map(|n| {
                let Definition::Formula(f) = n.definition else {
                    panic!("expected formula definition");
                };
                ((n.name.to_string(), n.scope), f.to_string())
            })
            .collect();
        assert!(!defs3.contains_key(&("nm_local".into(), Some(2))));
        assert_eq!(defs3.get(&("nm_global".into(), None)).map(String::as_str), Some("#REF!"));
        assert_eq!(b3.model.get_cell_formula(0, 1, 1).unwrap().as_deref(), Some("=#REF!"));
    }
}
