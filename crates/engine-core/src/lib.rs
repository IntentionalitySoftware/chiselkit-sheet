//! Typed, agent-facing workbook API over the `engine-base` fork of IronCalc.
//!
//! M1 is a thin wrapper: inputs go to IronCalc and `evaluate` runs IronCalc's
//! own full evaluation. M2 adds atomic batches (`apply_batch`) that evaluate
//! only what an edit reaches: a dependency graph kept across batches
//! (`graph.rs`) finds the cone of an edit, and `engine-base`'s partial pass
//! runs exactly those formulas. See STATUS.md for when the whole workbook is
//! evaluated instead.

mod graph;
mod journal;

use std::collections::{BTreeMap, BTreeSet, HashMap};

use engine_base::{cell::CellValue as RawValue, mock_time, types::CellType, Model};
use graph::{Footprint, Graph, Key};

pub use journal::{formula_hash, CellChange, Edit, MutationDiff, RecalcStats, RowDelta};

const WORKBOOK_NAME: &str = "Book1";
const LOCALE: &str = "en";
const LANGUAGE: &str = "en";
const TIMEZONE: &str = "UTC";
const LAST_ROW: i32 = 1_048_576;
const LAST_COLUMN: i32 = 16_384;

/// The evaluated value of one cell.
#[derive(Debug, Clone, PartialEq)]
pub enum CellValue {
    Blank,
    Number(f64),
    Text(String),
    Boolean(bool),
    Error(String),
}

impl CellValue {
    /// Typed equality: numbers by their bits.
    fn same(&self, other: &CellValue) -> bool {
        match (self, other) {
            (CellValue::Number(a), CellValue::Number(b)) => a.to_bits() == b.to_bits(),
            (a, b) => a == b,
        }
    }
}

/// A workbook evaluated by IronCalc's own engine.
pub struct Workbook {
    model: Model<'static>,
    /// Stable sheet IDs, by tab index. Sheets are only ever appended.
    ids: Vec<u32>,
    /// The last nonempty input of every authored cell, verbatim.
    inputs: BTreeMap<Key, String>,
    graph: Graph,
    tx_id: u64,
    /// Clock and seed of the last evaluation, `None` after an M1 one.
    clock: Option<i64>,
    seed: Option<u64>,
}

/// The area `(width, height)` each anchor tried to spill over.
type Tried = HashMap<Key, (i32, i32)>;

/// The work one batch does, collected over its evaluation steps.
#[derive(Default)]
struct Recalc {
    /// Values before the batch of every cell that may have moved.
    before: HashMap<Key, CellValue>,
    /// Cells evaluated or spilled over, whose value may have moved.
    touched: BTreeSet<Key>,
    /// Positions edited since the last step.
    edited: BTreeSet<Key>,
    /// Formulas that read the list of sheets when one was appended since
    /// the last step.
    resheeted: BTreeSet<Key>,
    fallback: bool,
}

fn valid_sheet_name(name: &str) -> bool {
    let invalid = ['\\', '/', '*', '?', ':', '[', ']'];
    !name.is_empty() && name.chars().count() <= 31 && !name.contains(&invalid[..])
}

impl Workbook {
    /// Creates an empty workbook with one sheet, `Sheet1`, in English, UTC and
    /// IronCalc's default date system.
    pub fn new() -> Result<Self, String> {
        let model = Model::new_empty(WORKBOOK_NAME, LOCALE, TIMEZONE, LANGUAGE)?;
        let ids = model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.sheet_id)
            .collect();
        Ok(Self {
            model,
            ids,
            inputs: BTreeMap::new(),
            graph: Graph::default(),
            tx_id: 0,
            clock: None,
            seed: None,
        })
    }

    /// Appends a sheet named `name`.
    pub fn add_sheet(&mut self, name: &str) -> Result<(), String> {
        self.model.add_sheet(name)?;
        let id = self
            .model
            .workbook
            .worksheets
            .last()
            .map_or(0, |w| w.sheet_id);
        self.ids.push(id);
        self.refresh_sheet_dependents();
        self.refresh_footprints(None);
        Ok(())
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
        self.write((sheet, row, column), input)
    }

    /// Recalculates every formula in the workbook.
    pub fn evaluate(&mut self) -> Result<(), String> {
        self.model.chisel_set_seed(None);
        self.model.evaluate();
        self.refresh_footprints(None);
        self.clock = None;
        self.seed = None;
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

    /// `(stable ID, name)` of every sheet, in tab order.
    pub fn sheet_catalog(&self) -> Vec<(u32, String)> {
        self.ids
            .iter()
            .zip(&self.model.workbook.worksheets)
            .map(|(id, w)| (*id, w.name.clone()))
            .collect()
    }

    /// `(stable ID, row, column)` of every authored cell and every cell a
    /// dynamic array spills over. Order is unspecified.
    pub fn cell_addresses(&self) -> Vec<(u32, i32, i32)> {
        let mut cells: BTreeSet<Key> = self.inputs.keys().copied().collect();
        for (anchor, footprint) in self.graph.footprints() {
            cells.extend(footprint.spilled(*anchor));
        }
        cells
            .into_iter()
            .map(|(sheet, row, column)| (self.ids[sheet as usize], row, column))
            .collect()
    }

    /// The last nonempty input written to a cell, verbatim; `None` for a cell
    /// never written or cleared.
    pub fn cell_input(&self, sheet_id: u32, row: i32, col: i32) -> Result<Option<String>, String> {
        let sheet = self.index(sheet_id).ok_or("unknown sheet ID")?;
        if !(1..=LAST_ROW).contains(&row) || !(1..=LAST_COLUMN).contains(&col) {
            return Err(format!("cell ({row}, {col}) is outside the sheet"));
        }
        Ok(self.inputs.get(&(sheet, row, col)).cloned())
    }

    /// Applies `ops` in order as one transaction and evaluates the result
    /// with the host clock (Unix milliseconds) and seed. Either every
    /// operation is committed or, on `Err`, nothing is.
    pub fn apply_batch(
        &mut self,
        ops: Vec<Edit>,
        clock_ms: i64,
        seed: u64,
    ) -> Result<(MutationDiff, RowDelta), String> {
        self.validate(&ops, seed)?;
        let runs = self.model.chisel_formulas_run();
        mock_time::set_mock_time(clock_ms);
        self.model.chisel_set_seed(Some(seed));
        let mut recalc = Recalc::default();
        let mut written: BTreeSet<Key> = BTreeSet::new();
        for op in &ops {
            match op {
                Edit::AddSheet { sheet_id, name } => {
                    // IronCalc evaluates the workbook when a sheet is added.
                    // Only a dynamic array can carry anything of that over to
                    // the final evaluation (which spill came first), so the
                    // edits so far are evaluated first if they reach one.
                    if !recalc.edited.is_empty() || !recalc.resheeted.is_empty() {
                        let cone = self
                            .graph
                            .cone(&recalc.edited, &self.forced(&recalc, clock_ms, seed));
                        if cone.order.iter().any(|k| self.graph.anchors.contains(k)) {
                            self.step(&mut recalc, clock_ms, seed);
                        }
                    }
                    self.model.chisel_append_sheet(name, *sheet_id)?;
                    self.ids.push(*sheet_id);
                    recalc.resheeted.extend(self.refresh_sheet_dependents());
                }
                Edit::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } => {
                    let key = (self.index(*sheet_id).ok_or("unknown sheet ID")?, *row, *col);
                    self.capture(key, &mut recalc.before);
                    self.write(key, input)?;
                    recalc.edited.insert(key);
                    written.insert(key);
                }
            }
        }
        self.step(&mut recalc, clock_ms, seed);
        self.tx_id += 1;
        let diff = self.diff(recalc, &written, runs);
        let delta = RowDelta {
            tx_id: self.tx_id,
            clock_ms,
            seed,
            ops,
        };
        Ok((diff, delta))
    }

    fn index(&self, sheet_id: u32) -> Option<u32> {
        self.ids
            .iter()
            .position(|id| *id == sheet_id)
            .map(|i| i as u32)
    }

    /// Rejects a batch that IronCalc would refuse part of.
    fn validate(&self, ops: &[Edit], seed: u64) -> Result<(), String> {
        if seed > i64::MAX as u64 {
            return Err("seed outside 0..=i64::MAX".into());
        }
        let mut ids = self.ids.clone();
        let mut names: Vec<String> = self
            .model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.name.to_uppercase())
            .collect();
        for op in ops {
            match op {
                Edit::AddSheet { sheet_id, name } => {
                    if *sheet_id == 0 || ids.contains(sheet_id) {
                        return Err(format!("sheet ID {sheet_id} is zero or taken"));
                    }
                    if !valid_sheet_name(name) || names.contains(&name.to_uppercase()) {
                        return Err(format!("invalid or duplicate sheet name '{name}'"));
                    }
                    ids.push(*sheet_id);
                    names.push(name.to_uppercase());
                }
                Edit::Set {
                    sheet_id, row, col, ..
                } => {
                    if !ids.contains(sheet_id) {
                        return Err(format!("unknown sheet ID {sheet_id}"));
                    }
                    if !(1..=LAST_ROW).contains(row) || !(1..=LAST_COLUMN).contains(col) {
                        return Err(format!("cell ({row}, {col}) is outside the sheet"));
                    }
                }
            }
        }
        Ok(())
    }

    /// Writes a cell and brings the graph up to date with it.
    fn write(&mut self, key: Key, input: &str) -> Result<(), String> {
        let (sheet, row, column) = key;
        self.model
            .set_user_input(sheet, row, column, input.to_string())?;
        if input.is_empty() {
            self.inputs.remove(&key);
        } else {
            self.inputs.insert(key, input.to_string());
        }
        let deps = self.model.chisel_formula_deps(sheet, row, column);
        self.graph.set(key, deps);
        Ok(())
    }

    /// Formulas that read the list of sheets are parsed again when a sheet
    /// is added; their precedents are read again too.
    /// Returns those formulas.
    fn refresh_sheet_dependents(&mut self) -> Vec<Key> {
        let keys: Vec<Key> = self.graph.sheets.iter().copied().collect();
        for key in &keys {
            let deps = self.model.chisel_formula_deps(key.0, key.1, key.2);
            self.graph.set(*key, deps);
        }
        keys
    }

    /// Formulas that change without an edit: those that read cells no
    /// formula names, and those that read the clock, the seed or the sheet
    /// list when it changed.
    fn forced(&self, recalc: &Recalc, clock_ms: i64, seed: u64) -> BTreeSet<Key> {
        let mut forced: BTreeSet<Key> = self.graph.dynamic.clone();
        if self.clock != Some(clock_ms) {
            forced.extend(self.graph.clock.iter().copied());
        }
        if self.seed != Some(seed) {
            forced.extend(self.graph.random.iter().copied());
        }
        forced.extend(recalc.resheeted.iter().copied());
        forced
    }

    /// Records the value of a cell before the batch changes it, with the
    /// array it belongs to: writing into an array resets it.
    fn capture(&self, key: Key, before: &mut HashMap<Key, CellValue>) {
        let mut cells = vec![key];
        let mut anchors = self.graph.covering(key);
        anchors.push(key);
        for anchor in anchors {
            if let Some(footprint) = self.graph.footprint(&anchor) {
                cells.push(anchor);
                cells.extend(footprint.spilled(anchor));
            }
        }
        for cell in cells {
            before.entry(cell).or_insert_with(|| self.value(cell));
        }
    }

    fn value(&self, (sheet, row, column): Key) -> CellValue {
        self.cell_value(sheet, row, column)
            .unwrap_or(CellValue::Blank)
    }

    /// Evaluates what changed since the last step: the cone of the edits in
    /// a partial pass, or the whole workbook if a dynamic array changes shape.
    fn step(&mut self, recalc: &mut Recalc, clock_ms: i64, seed: u64) {
        let forced = self.forced(recalc, clock_ms, seed);
        let cone = self.graph.cone(&recalc.edited, &forced);
        let mut scope = cone.order.clone();
        scope.extend(recalc.edited.iter().copied());
        recalc.edited.clear();
        recalc.resheeted.clear();
        for key in &cone.order {
            self.capture(*key, &mut recalc.before);
        }
        recalc.touched.extend(cone.order.iter().copied());
        let anchors: Vec<Key> = self.graph.anchors.iter().copied().collect();
        self.model.chisel_sync_anchor_order(&anchors);
        let cone_anchors: Vec<Key> = cone
            .order
            .iter()
            .filter(|k| self.graph.anchors.contains(*k))
            .copied()
            .collect();
        let snapshot = self.model.chisel_snapshot_spills(&cone_anchors);
        self.model.chisel_take_wanted();
        let completed = self.model.chisel_evaluate_cells(&cone.order);
        let wanted: Tried = self.model.chisel_take_wanted().into_iter().collect();
        let reshaped = cone_anchors
            .iter()
            .any(|a| shape(self.graph.footprint(a)) != shape(self.footprint_now(*a, &wanted)));
        if completed && !reshaped {
            self.refresh_footprints(Some((&scope, &wanted)));
        } else {
            self.model.chisel_restore_spills(&snapshot);
            let all: Vec<Key> = self.graph.formulas().copied().collect();
            for key in all {
                self.capture(key, &mut recalc.before);
            }
            recalc.touched.extend(self.graph.formulas().copied());
            self.model.chisel_take_wanted();
            self.model.evaluate();
            self.refresh_footprints(None);
            recalc.fallback = true;
        }
        for (anchor, footprint) in self.graph.footprints() {
            if recalc.fallback || cone_anchors.contains(anchor) {
                for cell in footprint.spilled(*anchor) {
                    // Cells newly spilled over were empty before the batch:
                    // only an empty cell, or one this batch cleared (and
                    // captured), can take a spilled value.
                    recalc.before.entry(cell).or_insert(CellValue::Blank);
                    recalc.touched.insert(cell);
                }
            }
        }
        // Former anchors overwritten by this batch: their old cells moved.
        recalc.touched.extend(recalc.before.keys().copied());
        self.clock = Some(clock_ms);
        self.seed = Some(seed);
    }

    /// What the anchor at `anchor` covers as the model stands.
    fn footprint_now(&self, anchor: Key, tried: &Tried) -> Option<Footprint> {
        let area = self.model.chisel_spill_area(anchor.0, anchor.1, anchor.2)?;
        // An array that could not spill (blocked, or circular because its
        // inputs read its own area) depends on every cell of the area it
        // wanted and writes none of them.
        if let Some(wanted) = tried.get(&anchor) {
            if let CellValue::Error(code) = self.value(anchor) {
                if code == "#SPILL!" || code == "#CIRC!" {
                    return Some(Footprint {
                        area: *wanted,
                        blocked: true,
                    });
                }
            }
        }
        (area != (1, 1)).then_some(Footprint {
            area,
            blocked: false,
        })
    }

    /// Reads back the footprints of the anchors in `scope` after an
    /// evaluation, given the areas they tried to spill over, or of every
    /// anchor when `None`.
    fn refresh_footprints(&mut self, scope: Option<(&[Key], &Tried)>) {
        let taken;
        let (keys, tried): (Vec<Key>, &Tried) = match scope {
            Some((keys, tried)) => (keys.to_vec(), tried),
            None => {
                taken = self.model.chisel_take_wanted().into_iter().collect();
                let mut keys: Vec<Key> = self.graph.anchors.iter().copied().collect();
                keys.extend(self.graph.footprints().map(|(k, _)| *k));
                (keys, &taken)
            }
        };
        let updates: Vec<(Key, Option<Footprint>)> = keys
            .into_iter()
            .map(|k| {
                let footprint = if self.graph.anchors.contains(&k) {
                    self.footprint_now(k, tried)
                } else {
                    None
                };
                (k, footprint)
            })
            .collect();
        for (key, footprint) in updates {
            self.graph.set_footprint(key, footprint);
        }
    }

    fn diff(&self, recalc: Recalc, written: &BTreeSet<Key>, runs: u64) -> MutationDiff {
        let change = |key: Key, before: CellValue, after: CellValue| {
            let (sheet, row, col) = key;
            CellChange {
                sheet_id: self.ids[sheet as usize],
                row,
                col,
                before,
                after,
                formula_hash: self
                    .inputs
                    .get(&key)
                    .filter(|raw| raw.starts_with('='))
                    .map(|raw| formula_hash(raw)),
            }
        };
        let id_order = |c: &CellChange| (c.sheet_id, c.row, c.col);
        let mut changed_inputs: Vec<CellChange> = written
            .iter()
            .map(|k| {
                let before = recalc.before.get(k).cloned().unwrap_or(CellValue::Blank);
                change(*k, before, self.value(*k))
            })
            .collect();
        let mut recomputed_dependents: Vec<CellChange> = recalc
            .touched
            .iter()
            .filter(|k| !written.contains(*k))
            .filter_map(|k| {
                let before = recalc.before.get(k).cloned().unwrap_or(CellValue::Blank);
                let after = self.value(*k);
                (!before.same(&after)).then(|| change(*k, before, after))
            })
            .collect();
        changed_inputs.sort_by_key(id_order);
        recomputed_dependents.sort_by_key(id_order);
        MutationDiff {
            tx_id: self.tx_id,
            changed_inputs,
            recomputed_dependents,
            stats: RecalcStats {
                cells_evaluated: self.model.chisel_formulas_run() - runs,
                full_recalc_fallback: recalc.fallback,
                reason: recalc.fallback.then(|| "spill_shape_change".to_string()),
            },
        }
    }
}

/// What of a footprint decides which cells hold values: whether the anchor
/// is blocked and, if it is not, the area it spills over.
fn shape(footprint: Option<Footprint>) -> Option<(bool, (i32, i32))> {
    footprint.map(|f| (f.blocked, if f.blocked { (0, 0) } else { f.area }))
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
