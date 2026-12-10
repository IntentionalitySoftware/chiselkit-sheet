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
mod policy;

use std::collections::{BTreeMap, BTreeSet, HashMap};

use engine_base::chisel::PassPlan;
use engine_base::{cell::CellValue as RawValue, mock_time, types::CellType, Model};
use graph::{Footprint, Graph, Key, Plan, Spill};
use policy::{Committed, Op, Policy};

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
    /// The static graph the eligibility of a full pass is decided on.
    policy: Policy,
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
    /// Why the whole workbook was evaluated, if it was.
    fallback: Option<&'static str>,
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
            policy: Policy::default(),
            tx_id: 0,
            clock: None,
            seed: None,
        })
    }

    /// Appends a sheet named `name`.
    pub fn add_sheet(&mut self, name: &str) -> Result<(), String> {
        self.policy.invalidate();
        self.model.add_sheet(name)?;
        let id = self
            .model
            .workbook
            .worksheets
            .last()
            .map_or(0, |w| w.sheet_id);
        self.ids.push(id);
        let all: Vec<Key> = self.graph.formulas().copied().collect();
        self.refresh_sheet_dependents(all);
        self.absorb_reads();
        self.refresh_footprints();
        self.refresh_circular();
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
        self.policy.invalidate();
        self.write((sheet, row, column), input)
    }

    /// Recalculates every formula in the workbook.
    pub fn evaluate(&mut self) -> Result<(), String> {
        self.policy.invalidate();
        self.model.chisel_set_seed(None);
        self.model.evaluate();
        self.absorb_reads();
        self.refresh_footprints();
        self.refresh_circular();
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
        let decision = self.decide(&ops, clock_ms, seed);
        let mut recalc = Recalc::default();
        let mut written: BTreeSet<Key> = BTreeSet::new();
        // What every written cell held before the batch: a sheet appended
        // earlier in the batch may already have evaluated over it.
        for op in &ops {
            if let Edit::Set {
                sheet_id, row, col, ..
            } = op
            {
                match self.index(*sheet_id) {
                    Some(sheet) => self.capture((sheet, *row, *col), &mut recalc.before),
                    None => {
                        let at = self.ids.len() as u32
                            + ops
                                .iter()
                                .filter_map(|o| match o {
                                    Edit::AddSheet { sheet_id: id, .. } => Some(id),
                                    _ => None,
                                })
                                .position(|id| id == sheet_id)
                                .unwrap_or(0) as u32;
                        recalc
                            .before
                            .entry((at, *row, *col))
                            .or_insert(CellValue::Blank);
                    }
                }
            }
        }
        if let Some(reason) = decision.reason {
            // As the oracle does: every sheet added evaluates the workbook,
            // then the end of the batch does.
            let all: Vec<Key> = self.graph.formulas().copied().collect();
            for key in all {
                self.capture(key, &mut recalc.before);
            }
            for op in &ops {
                match op {
                    Edit::AddSheet { sheet_id, name } => {
                        let end = self.ids.len() as u32;
                        self.model.insert_sheet(name, end, Some(*sheet_id))?;
                        self.ids.push(*sheet_id);
                        let all: Vec<Key> = self.graph.formulas().copied().collect();
                        self.refresh_sheet_dependents(all);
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
                        written.insert(key);
                    }
                }
            }
            self.policy.commit(decision);
            self.evaluate_all(&mut recalc, clock_ms, seed, reason);
        } else {
            let mut rebound: Vec<Key> = Vec::new();
            for op in &ops {
                match op {
                    Edit::AddSheet { sheet_id, name } => {
                        let reparsed = self.model.chisel_append_sheet(name, *sheet_id)?;
                        self.ids.push(*sheet_id);
                        // Upstream's append parses every formula again: one
                        // whose parse changed reads something else now.
                        rebound.extend(reparsed.iter().copied());
                        self.refresh_sheet_dependents(reparsed);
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
            let mut formulas = decision.formulas.clone();
            formulas.extend(self.graph.unsettled.iter().copied());
            formulas.extend(self.graph.dependents(&rebound));
            formulas.extend(rebound);
            formulas.retain(|k| self.graph.is_formula(k));
            self.policy.commit(decision);
            let plan = self.plan(&formulas);
            self.run_step(&mut recalc, plan, clock_ms, seed);
        }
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
        self.model.chisel_forget_reads(sheet, row, column);
        let deps = self.model.chisel_formula_deps(sheet, row, column);
        self.graph.set(key, deps);
        Ok(())
    }

    /// Formulas are parsed again when a sheet is added: those that read the
    /// list of sheets, and those in `reparsed` whose parsed formula changed,
    /// have their precedents read again. Returns those formulas.
    fn refresh_sheet_dependents(&mut self, reparsed: Vec<Key>) -> Vec<Key> {
        let mut keys: Vec<Key> = self.graph.sheets.iter().copied().collect();
        keys.extend(reparsed);
        keys.sort_unstable();
        keys.dedup();
        for key in &keys {
            let deps = self.model.chisel_formula_deps(key.0, key.1, key.2);
            self.graph.set(*key, deps);
        }
        keys
    }

    /// Decides, before the batch changes anything, whether it may be
    /// evaluated by a full pass and which formulas it affects otherwise.
    fn decide(&mut self, ops: &[Edit], clock_ms: i64, seed: u64) -> policy::Decision {
        let mut ids = self.ids.clone();
        let mut steps = Vec::with_capacity(ops.len());
        for op in ops {
            match op {
                Edit::AddSheet { sheet_id, name } => {
                    ids.push(*sheet_id);
                    steps.push(Op::AddSheet(name));
                }
                Edit::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } => {
                    let sheet = ids.iter().position(|id| id == sheet_id).unwrap_or(0) as u32;
                    steps.push(Op::Set((sheet, *row, *col), input));
                }
            }
        }
        let mut policy = std::mem::take(&mut self.policy);
        let value = |key: Key| self.value(key);
        let committed = Committed {
            model: &self.model,
            inputs: &self.inputs,
            graph: &self.graph,
            value: &value,
            clock_changed: self.clock != Some(clock_ms),
            seed_changed: self.seed != Some(seed),
        };
        let decision = policy.decide(&committed, &steps);
        self.policy = policy;
        decision
    }

    /// How a partial pass evaluates `formulas`: anchors first, in the
    /// anchor order, then the others, each after what it reads.
    fn plan(&self, formulas: &BTreeSet<Key>) -> Plan {
        let anchors: Vec<Key> = formulas
            .iter()
            .filter(|k| self.graph.anchors.contains(*k))
            .copied()
            .collect();
        let ordered: Vec<Key> = self
            .policy
            .order(formulas, &self.graph)
            .into_iter()
            .filter(|k| !self.graph.anchors.contains(k))
            .collect();
        Plan {
            members: formulas.iter().copied().collect(),
            anchors,
            ordered,
            natural: Vec::new(),
        }
    }

    /// Evaluates the whole workbook, as `evaluate()` does, for `reason`.
    fn evaluate_all(
        &mut self,
        recalc: &mut Recalc,
        clock_ms: i64,
        seed: u64,
        reason: &'static str,
    ) {
        self.graph.take_anchors_changed();
        self.model.chisel_take_reads();
        self.model.evaluate();
        self.absorb_reads();
        self.refresh_footprints();
        self.refresh_circular();
        let all: Vec<Key> = self.graph.formulas().copied().collect();
        recalc.touched.extend(all);
        for (anchor, footprint) in self.graph.footprints() {
            for cell in footprint.spilled(*anchor) {
                recalc.before.entry(cell).or_insert(CellValue::Blank);
                recalc.touched.insert(cell);
            }
        }
        recalc.touched.extend(recalc.before.keys().copied());
        recalc.fallback = Some(reason);
        recalc.edited.clear();
        self.clock = Some(clock_ms);
        self.seed = Some(seed);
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

    /// Evaluates `plan` in a partial pass or, if a dynamic array changes
    /// shape or the pass needs the rest of the workbook, the whole workbook.
    fn run_step(&mut self, recalc: &mut Recalc, plan: Plan, clock_ms: i64, seed: u64) {
        // Anchors overwritten by something else: their footprint led the
        // plan to what read their area; it is gone now.
        for key in &recalc.edited {
            if !self.graph.anchors.contains(key) && self.graph.footprint(key).is_some() {
                self.graph.set_footprint(*key, None);
            }
        }
        recalc.edited.clear();
        recalc.resheeted.clear();
        self.graph.clear_left_cycles();
        for key in &plan.members {
            self.capture(*key, &mut recalc.before);
        }
        recalc.touched.extend(plan.members.iter().copied());
        if self.graph.take_anchors_changed() {
            let anchors: Vec<Key> = self.graph.anchors.iter().copied().collect();
            self.model.chisel_sync_anchor_order(&anchors);
        }
        let snapshot = self.model.chisel_snapshot(&plan.members);
        self.model.chisel_take_wanted();
        let pass = PassPlan {
            circular: if plan.anchors.is_empty() {
                Vec::new()
            } else {
                self.graph.circular_areas()
            },
            anchors: plan.anchors,
            ordered: plan.ordered,
            natural: plan.natural,
        };
        let completed = self.model.chisel_partial_pass(&pass);
        let wanted: Tried = self.model.chisel_take_wanted().into_iter().collect();
        let footprints: Vec<(Key, Option<Footprint>)> = pass
            .anchors
            .iter()
            .map(|a| (*a, self.footprint_now(*a, &wanted)))
            .collect();
        let reshaped = footprints
            .iter()
            .any(|(a, f)| self.graph.footprint(a) != *f);
        if completed && !reshaped {
            self.absorb_reads();
            for key in &plan.members {
                let circular = self.value(*key) == CellValue::Error("#CIRC!".into());
                self.graph.set_circular_value(*key, circular);
            }
            for (anchor, footprint) in footprints {
                self.graph.set_footprint(anchor, footprint);
                for cell in footprint.map(|f| f.spilled(anchor)).unwrap_or_default() {
                    // Cells newly spilled over were empty before the batch:
                    // only an empty cell, or one this batch cleared (and
                    // captured), can take a spilled value.
                    recalc.before.entry(cell).or_insert(CellValue::Blank);
                    recalc.touched.insert(cell);
                }
            }
            self.settle(&pass.anchors);
        } else {
            self.model.chisel_restore(&snapshot);
            self.model.chisel_take_reads();
            let all: Vec<Key> = self.graph.formulas().copied().collect();
            for key in &all {
                self.capture(*key, &mut recalc.before);
            }
            recalc.touched.extend(all);
            self.model.evaluate();
            self.absorb_reads();
            self.refresh_footprints();
            self.refresh_circular();
            for (anchor, footprint) in self.graph.footprints() {
                for cell in footprint.spilled(*anchor) {
                    recalc.before.entry(cell).or_insert(CellValue::Blank);
                    recalc.touched.insert(cell);
                }
            }
            recalc.fallback = Some("spill_shape_change");
        }
        // Former anchors overwritten by this batch: their old cells moved.
        recalc.touched.extend(recalc.before.keys().copied());
        self.clock = Some(clock_ms);
        self.seed = Some(seed);
    }

    /// Records which formulas evaluated to `#CIRC!`.
    fn refresh_circular(&mut self) {
        let all: Vec<Key> = self.graph.formulas().copied().collect();
        for key in all {
            let circular = self.value(key) == CellValue::Error("#CIRC!".into());
            self.graph.set_circular_value(key, circular);
        }
    }

    /// Puts what the formulas read when they last ran into the graph.
    fn absorb_reads(&mut self) {
        let reads = self.model.chisel_take_reads();
        let mut resolved = reads.resolved;
        for (key, formulas) in reads.formulas {
            let areas = resolved.remove(&key).unwrap_or_default();
            self.graph.set_reads(key, formulas, areas);
        }
    }

    /// What the anchor at `anchor` covers as the model stands, given the
    /// areas anchors tried to spill over in the last evaluation.
    fn footprint_now(&self, anchor: Key, tried: &Tried) -> Option<Footprint> {
        let area = self.model.chisel_spill_area(anchor.0, anchor.1, anchor.2)?;
        if area != (1, 1) {
            return Some(Footprint {
                area,
                spill: Spill::Spilled,
            });
        }
        // An array that could not spill (blocked, or circular because its
        // inputs read its own area) depends on every cell of the area it
        // wanted and writes none of them. An array that did spill can still
        // hold an error in its first cell.
        let wanted = tried.get(&anchor).copied().or_else(|| {
            self.graph
                .footprint(&anchor)
                .filter(|f| f.spill != Spill::Spilled)
                .map(|f| f.area)
        })?;
        if wanted == (1, 1) {
            return None;
        }
        let spill = match self.value(anchor) {
            CellValue::Error(code) if code == "#SPILL!" => Spill::Blocked,
            CellValue::Error(code) if code == "#CIRC!" => Spill::Circular,
            _ => return None,
        };
        Some(Footprint {
            area: wanted,
            spill,
        })
    }

    /// Reads back the footprints of every anchor after a whole-workbook
    /// evaluation.
    fn refresh_footprints(&mut self) {
        let tried: Tried = self.model.chisel_take_wanted().into_iter().collect();
        let mut keys: Vec<Key> = self.graph.anchors.iter().copied().collect();
        keys.extend(self.graph.footprints().map(|(k, _)| *k));
        keys.sort_unstable();
        keys.dedup();
        let updates: Vec<(Key, Option<Footprint>)> = keys
            .into_iter()
            .map(|k| {
                let footprint = if self.graph.anchors.contains(&k) {
                    self.footprint_now(k, &tried)
                } else {
                    None
                };
                (k, footprint)
            })
            .collect();
        for (key, footprint) in updates {
            self.graph.set_footprint(key, footprint);
        }
        let circular: Vec<Key> = self.graph.circular().copied().collect();
        self.graph.unsettled.clear();
        self.settle(&circular);
    }

    /// A circular anchor marked before another array spilled into its area
    /// is not where `evaluate()` leaves it: the next evaluation finds it
    /// blocked. Such anchors are run by the next batch.
    fn settle(&mut self, anchors: &[Key]) {
        for anchor in anchors {
            let unsettled = match self.graph.footprint(anchor) {
                Some(f) if f.spill == Spill::Circular => f
                    .area_cells(*anchor)
                    .into_iter()
                    .any(|(sheet, row, column)| self.model.chisel_occupied(sheet, row, column)),
                _ => false,
            };
            if unsettled {
                self.graph.unsettled.insert(*anchor);
            } else {
                self.graph.unsettled.remove(anchor);
            }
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
                full_recalc_fallback: recalc.fallback.is_some(),
                reason: recalc.fallback.map(str::to_string),
            },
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

#[cfg(test)]
mod batch_tests {
    use super::*;

    fn set(row: i32, col: i32, input: &str) -> Edit {
        Edit::Set {
            sheet_id: 1,
            row,
            col,
            input: input.to_string(),
        }
    }

    fn apply(wb: &mut Workbook, ops: Vec<Edit>) -> RecalcStats {
        wb.apply_batch(ops, 0, 0).unwrap().0.stats
    }

    fn value(wb: &Workbook, row: i32, col: i32) -> CellValue {
        wb.cell_value(0, row, col).unwrap()
    }

    fn circ() -> CellValue {
        CellValue::Error("#CIRC!".into())
    }

    #[test]
    fn cycle_is_entered_where_evaluate_enters_it() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, "=D1"),
                set(1, 2, "4"),
                set(1, 3, "=ISERROR(B1)"),
                set(1, 4, "=B1+C1"),
            ],
        );
        let stats = apply(&mut wb, vec![set(1, 2, "=D1")]);
        assert_eq!(value(&wb, 1, 1), circ());
        assert_eq!(value(&wb, 1, 2), circ());
        assert_eq!(value(&wb, 1, 3), CellValue::Boolean(true));
        assert_eq!(value(&wb, 1, 4), circ());
        assert_eq!(stats.cells_evaluated, 4);
    }

    #[test]
    fn inactive_back_edge_is_a_disclosed_cycle_pass() {
        let mut wb = Workbook::new().unwrap();
        let mut chain: Vec<Edit> = (1..65)
            .map(|r| set(r, 1, &format!("=A{}+1", r + 1)))
            .collect();
        chain.push(set(65, 1, "=IF(FALSE,A1,0)+B1"));
        apply(&mut wb, chain);
        let stats = apply(&mut wb, vec![set(1, 2, "1")]);
        assert_eq!(value(&wb, 1, 1), CellValue::Number(65.0));
        assert!(stats.full_recalc_fallback);
        assert_eq!(stats.reason.as_deref(), Some("cycle"));
    }

    #[test]
    fn retargeted_indirect_forgets_its_old_target() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, "B1"),
                set(1, 2, "2"),
                set(1, 3, "3"),
                set(1, 4, "=INDIRECT(A1)"),
                set(1, 5, "=D1+1"),
            ],
        );
        assert_eq!(apply(&mut wb, vec![set(1, 1, "C1")]).cells_evaluated, 2);
        assert_eq!(apply(&mut wb, vec![set(1, 2, "9")]).cells_evaluated, 0);
        assert_eq!(apply(&mut wb, vec![set(1, 3, "8")]).cells_evaluated, 2);
        assert_eq!(value(&wb, 1, 5), CellValue::Number(9.0));
    }

    #[test]
    fn unrelated_edit_runs_no_offset_or_range_reader() {
        let mut wb = Workbook::new().unwrap();
        let mut ops = Vec::new();
        for r in 1..4 {
            ops.push(set(r, 1, "1"));
            ops.push(set(r, 2, &r.to_string()));
            ops.push(set(r, 3, &(10 * r).to_string()));
            ops.push(set(
                r,
                4,
                &format!("=SUM(OFFSET(B{r},0,A{r}))+SUM(B{r}:(C{r}))"),
            ));
        }
        apply(&mut wb, ops);
        assert_eq!(apply(&mut wb, vec![set(4, 5, "7")]).cells_evaluated, 0);
        assert_eq!(apply(&mut wb, vec![set(2, 3, "5")]).cells_evaluated, 1);
        assert_eq!(value(&wb, 2, 4), CellValue::Number(12.0));
    }

    #[test]
    fn rand_in_a_lambda_keeps_its_authored_site() {
        let mut wb = Workbook::new().unwrap();
        wb.apply_batch(
            vec![
                set(1, 2, "1"),
                set(1, 1, "=LAMBDA(x,IF(x,RAND(),RAND()))(B1)"),
            ],
            0,
            31,
        )
        .unwrap();
        let expected = engine_base::chisel::keyed_random(31, &[1, 1, 1, 0]);
        assert_eq!(value(&wb, 1, 1), CellValue::Number(expected));
        wb.apply_batch(vec![set(1, 2, "0")], 0, 31).unwrap();
        let expected = engine_base::chisel::keyed_random(31, &[1, 1, 1, 1]);
        assert_eq!(value(&wb, 1, 1), CellValue::Number(expected));
    }

    #[test]
    fn circular_anchor_settles_once_its_area_is_taken() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 2, "=SEQUENCE(2,1,B2+5)"),
                set(2, 1, "=SEQUENCE(1,2,90)"),
            ],
        );
        assert_eq!(value(&wb, 1, 2), circ());
        assert_eq!(value(&wb, 2, 2), CellValue::Number(91.0));
        apply(&mut wb, vec![set(5, 5, "8")]);
        assert_eq!(value(&wb, 1, 2), CellValue::Error("#SPILL!".into()));
    }

    #[test]
    fn blocked_rewrite_learns_the_anchor_order() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 2, "=SEQUENCE(1,2)"),
                set(1, 3, "=SEQUENCE(1+F4)"),
                set(2, 1, "=IF(C2=0,SEQUENCE(1,3),0)"),
            ],
        );
        apply(&mut wb, vec![set(1, 2, "=SEQUENCE(1,2,C2)")]);
        let stats = apply(&mut wb, vec![set(4, 6, "1")]);
        assert!(stats.full_recalc_fallback);
        assert_eq!(value(&wb, 1, 2), CellValue::Error("#SPILL!".into()));
        assert_eq!(value(&wb, 2, 1), circ());
        assert_eq!(value(&wb, 2, 3), CellValue::Number(2.0));
    }

    #[test]
    fn stable_circular_footprint_is_a_disclosed_cycle_pass() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 4, "1"),
                set(1, 1, "=SEQUENCE(2,1,IF(D1>0,10,A2+D1))"),
            ],
        );
        apply(&mut wb, vec![set(1, 4, "0")]);
        let stats = apply(&mut wb, vec![set(1, 4, "-1")]);
        assert!(stats.full_recalc_fallback);
        assert_eq!(stats.reason.as_deref(), Some("cycle"));
        assert_eq!(value(&wb, 1, 1), circ());
    }

    fn add_sheet(sheet_id: u32, name: &str) -> Edit {
        Edit::AddSheet {
            sheet_id,
            name: name.to_string(),
        }
    }

    #[test]
    fn computed_indirect_finds_a_sheet_appended_later() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![set(1, 3, "7"), set(2, 2, "=INDIRECT(\"New!D\"&C1)")],
        );
        assert_eq!(value(&wb, 2, 2), CellValue::Error("#REF!".into()));
        apply(&mut wb, vec![add_sheet(703, "New")]);
        assert_eq!(value(&wb, 2, 2), CellValue::Number(0.0));
    }

    #[test]
    fn reference_to_a_missing_sheet_binds_when_it_is_appended() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![set(1, 3, "3"), set(4, 2, "=SUM(OFFSET(New!B1,0,0,2,C1))")],
        );
        apply(&mut wb, vec![add_sheet(703, "New")]);
        assert_eq!(value(&wb, 4, 2), CellValue::Number(0.0));
    }

    #[test]
    fn written_cell_reports_its_value_before_the_batch() {
        let mut wb = Workbook::new().unwrap();
        let (diff, _) = wb
            .apply_batch(
                vec![set(4, 2, "=A3:D3"), add_sheet(703, "New"), set(4, 4, "1")],
                0,
                0,
            )
            .unwrap();
        let d4 = diff
            .changed_inputs
            .iter()
            .find(|c| (c.row, c.col) == (4, 4))
            .unwrap();
        assert_eq!(d4.before, CellValue::Blank);
        assert_eq!(d4.after, CellValue::Number(1.0));
    }

    #[test]
    fn write_into_an_unsized_array_blocks_it() {
        let mut wb = Workbook::new().unwrap();
        apply(&mut wb, vec![set(3, 2, "=D2:D4"), set(2, 3, "=B3#")]);
        apply(&mut wb, vec![set(3, 3, "5")]);
        assert_eq!(value(&wb, 2, 3), CellValue::Error("#SPILL!".into()));
    }
}
