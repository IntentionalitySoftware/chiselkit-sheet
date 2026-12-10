//! ChiselKit hooks, compiled only with the `chiselkit` feature.
//!
//! This module adds what an incremental driver outside the crate needs and
//! upstream does not offer, without changing how anything evaluates when the
//! feature is off:
//!
//! * the static precedents of a formula cell, read from its parsed formula;
//! * a *partial pass*: the ordinary pass machinery of `evaluation.rs`, run
//!   over a given list of cells (the frontier) while every other formula is
//!   taken as already evaluated in this pass;
//! * a count of the formulas actually run, taken where a formula runs;
//! * the area a dynamic array tried to spill over, also when it could not;
//! * appending a sheet without evaluating the workbook;
//! * host-keyed randomness for `RAND`, `RANDBETWEEN` and `RANDARRAY`.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};

use crate::calc_result::CalcResult;
use crate::evaluation::{CellKey, CellState, FormulaCell, KeyBuild};
use crate::expressions::parser::Node;
use crate::expressions::types::CellReferenceIndex;
use crate::functions::Function;
use crate::model::Model;
use crate::types::{ArrayKind, Cell};

/// The evaluation state the hooks keep, a field of `Evaluation`.
#[derive(Default)]
pub(crate) struct Hooks {
    /// During a partial pass, the cells it evaluates. A formula outside it is
    /// read as it is stored, as if it had been evaluated in this pass.
    pub(crate) frontier: Option<HashSet<CellKey, KeyBuild>>,
    /// Formulas run since the model was created. A formula runs when its
    /// parsed formula is executed: a repeat after an unwind or a restart
    /// counts again, a cell marked circular without running does not.
    pub(crate) formulas_run: u64,
    /// The area `(width, height)` each dynamic anchor last tried to spill
    /// over, whether it could or not.
    pub(crate) wanted: HashMap<CellKey, (i32, i32), KeyBuild>,
    /// When set, `RAND`, `RANDBETWEEN` and `RANDARRAY` draw from this seed,
    /// keyed by the cell and the call site, instead of the system generator.
    pub(crate) seed: Option<u64>,
    /// When set, appending a sheet does not evaluate the workbook.
    pub(crate) defer_evaluation: bool,
}

impl Hooks {
    #[inline]
    pub(crate) fn outside_frontier(&self, key: &CellKey) -> bool {
        matches!(&self.frontier, Some(frontier) if !frontier.contains(key))
    }

    /// The state of a cell outside the frontier of a partial pass: evaluated.
    #[inline]
    pub(crate) fn assumed_state(&self, key: &CellKey) -> Option<CellState> {
        self.outside_frontier(key).then_some(CellState::Evaluated)
    }
}

/// `(sheet index, row, column, last row, last column)`, all inclusive.
pub type Area = (u32, i32, i32, i32, i32);

/// `(sheet index, row, column)` of a cell.
pub type Position = (u32, i32, i32);

/// A cell's row, column and contents.
type Saved = (i32, i32, Cell);

/// What a formula reads, found in its parsed formula.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct FormulaDeps {
    /// Cells read, `(sheet index, row, column)`.
    pub cells: Vec<(u32, i32, i32)>,
    /// Ranges read.
    pub ranges: Vec<Area>,
    /// Calls NOW or TODAY.
    pub clock: bool,
    /// Calls RAND, RANDBETWEEN or RANDARRAY.
    pub random: bool,
    /// Reads cells that cannot be known from the formula alone (INDIRECT,
    /// OFFSET, a range built by `:` from expressions, names, tables).
    pub dynamic: bool,
    /// Depends on the list of sheets: a reference to a sheet that does not
    /// exist, SHEET or SHEETS.
    pub sheets: bool,
    /// The cell is the anchor of a dynamic array.
    pub anchor: bool,
}

/// The anchors and spill cells a partial pass may change, as they were.
pub struct SpillSnapshot {
    anchor_order: Vec<CellReferenceIndex>,
    cells: Vec<(CellReferenceIndex, Vec<Saved>)>,
}

fn place(value: i32, absolute: bool, base: i32) -> i32 {
    if absolute {
        value
    } else {
        value + base
    }
}

fn walk(node: &Node, at: (i32, i32), deps: &mut FormulaDeps) {
    use Node::*;
    let (row, column) = at;
    match node {
        ReferenceKind {
            sheet_index,
            absolute_row,
            absolute_column,
            row: r,
            column: c,
            ..
        } => deps.cells.push((
            *sheet_index,
            place(*r, *absolute_row, row),
            place(*c, *absolute_column, column),
        )),
        RangeKind {
            sheet_index,
            absolute_row1,
            absolute_column1,
            row1,
            column1,
            absolute_row2,
            absolute_column2,
            row2,
            column2,
            ..
        } => {
            let r1 = place(*row1, *absolute_row1, row);
            let r2 = place(*row2, *absolute_row2, row);
            let c1 = place(*column1, *absolute_column1, column);
            let c2 = place(*column2, *absolute_column2, column);
            deps.ranges
                .push((*sheet_index, r1.min(r2), c1.min(c2), r1.max(r2), c1.max(c2)));
        }
        WrongReferenceKind { .. } | WrongRangeKind { .. } => deps.sheets = true,
        OpRangeKind { left, right } => {
            deps.dynamic = true;
            walk(left, at, deps);
            walk(right, at, deps);
        }
        OpIntersectKind { left, right }
        | OpConcatenateKind { left, right }
        | OpSumKind { left, right, .. }
        | OpProductKind { left, right, .. }
        | OpPowerKind { left, right }
        | CompareKind { left, right, .. } => {
            walk(left, at, deps);
            walk(right, at, deps);
        }
        OpUnionKind(areas) => areas.iter().for_each(|a| walk(a, at, deps)),
        FunctionKind { kind, args } => {
            match kind {
                Function::Now | Function::Today => deps.clock = true,
                Function::Rand | Function::Randbetween | Function::Randarray => deps.random = true,
                Function::Sheet | Function::Sheets => deps.sheets = true,
                _ => {}
            }
            if kind.returns_reference() {
                deps.dynamic = true;
            }
            args.iter().for_each(|a| walk(a, at, deps));
        }
        LambdaDefKind { body, .. } => walk(body, at, deps),
        LambdaCallKind { lambda, args } => {
            walk(lambda, at, deps);
            args.iter().for_each(|a| walk(a, at, deps));
        }
        NamedFunctionKind { id, args, .. } => {
            if id.is_none() {
                deps.dynamic = true;
            }
            args.iter().for_each(|a| walk(a, at, deps));
        }
        DefinedNameKind { .. } | TableNameKind(_) => deps.dynamic = true,
        ImplicitIntersection { child, .. } | SpillRangeOperator { child } => walk(child, at, deps),
        UnaryKind { right, .. } => walk(right, at, deps),
        BooleanKind(_)
        | NumberKind(_)
        | StringKind(_)
        | ArrayKind(_)
        | NamedVariableKind { .. }
        | ErrorKind(_)
        | ParseErrorKind { .. }
        | EmptyArgKind => {}
    }
}

/// The `Function` nodes of `kind` in `node`, left to right as written.
fn call_sites<'n>(node: &'n Node, kind: &Function, found: &mut Vec<&'n Function>) {
    use Node::*;
    match node {
        FunctionKind { kind: k, args } => {
            if k == kind {
                found.push(k);
            }
            args.iter().for_each(|a| call_sites(a, kind, found));
        }
        OpRangeKind { left, right }
        | OpIntersectKind { left, right }
        | OpConcatenateKind { left, right }
        | OpSumKind { left, right, .. }
        | OpProductKind { left, right, .. }
        | OpPowerKind { left, right }
        | CompareKind { left, right, .. } => {
            call_sites(left, kind, found);
            call_sites(right, kind, found);
        }
        OpUnionKind(areas) => areas.iter().for_each(|a| call_sites(a, kind, found)),
        LambdaDefKind { body, .. } => call_sites(body, kind, found),
        LambdaCallKind { lambda, args } => {
            call_sites(lambda, kind, found);
            args.iter().for_each(|a| call_sites(a, kind, found));
        }
        NamedFunctionKind { args, .. } => args.iter().for_each(|a| call_sites(a, kind, found)),
        ImplicitIntersection { child, .. } | SpillRangeOperator { child } => {
            call_sites(child, kind, found)
        }
        UnaryKind { right, .. } => call_sites(right, kind, found),
        _ => {}
    }
}

const GOLDEN: u64 = 0x9e37_79b9_7f4a_7c15;

/// One SplitMix64 step of `x` with `word` folded in.
fn mix(x: u64, word: u64) -> u64 {
    let mut z = (x ^ word).wrapping_add(GOLDEN);
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}

fn unit(x: u64) -> f64 {
    (x >> 11) as f64 * (1.0 / (1u64 << 53) as f64)
}

/// The value keyed by `seed` and the words, as RAND returns it.
pub fn keyed_random(seed: u64, words: &[u64]) -> f64 {
    unit(words.iter().fold(seed, |x, word| mix(x, *word)))
}

struct Site {
    state: u64,
    draws: u64,
}

thread_local! {
    /// The random call sites running, innermost last.
    static SITES: RefCell<Vec<Site>> = const { RefCell::new(Vec::new()) };
}

/// The next number of the innermost keyed call site, if one is running. The
/// first draw of a site is the keyed value itself; RANDARRAY draws more.
pub(crate) fn host_random() -> Option<f64> {
    SITES.with(|sites| {
        let mut sites = sites.borrow_mut();
        let site = sites.last_mut()?;
        let x = if site.draws == 0 {
            site.state
        } else {
            mix(site.state, site.draws)
        };
        site.draws += 1;
        Some(unit(x))
    })
}

/// Runs a random function with a keyed site when the model has a host seed.
/// `None` for every other function, or without a seed.
pub(crate) fn host_function(
    model: &mut Model,
    kind: &Function,
    args: &[Node],
    cell: CellReferenceIndex,
) -> Option<CalcResult> {
    let family: u64 = match kind {
        Function::Rand => 0,
        Function::Randbetween => 1,
        Function::Randarray => 2,
        _ => return None,
    };
    let seed = model.evaluation.chisel.seed?;
    let site = model.call_site(kind, cell);
    let sheet_id = model
        .workbook
        .worksheets
        .get(cell.sheet as usize)
        .map_or(0, |w| w.sheet_id) as u64;
    let mut state = [sheet_id, cell.row as u64, cell.column as u64, site]
        .iter()
        .fold(seed, |x, word| mix(x, *word));
    if family != 0 {
        state = mix(state, family << 32);
    }
    SITES.with(|sites| sites.borrow_mut().push(Site { state, draws: 0 }));
    let result = match family {
        0 => model.fn_rand(args, cell),
        1 => model.fn_randbetween(args, cell),
        _ => model.fn_randarray(args, cell),
    };
    SITES.with(|sites| sites.borrow_mut().pop());
    Some(result)
}

fn key(cell: CellReferenceIndex) -> CellKey {
    (cell.sheet, cell.row, cell.column)
}

impl Model<'_> {
    /// The zero-based left-to-right ordinal of the call `kind` among the calls
    /// of the same function in the formula of `cell`; `u64::MAX` when the call
    /// is not in that formula (a name or a lambda defined elsewhere).
    fn call_site(&self, kind: &Function, cell: CellReferenceIndex) -> u64 {
        let Some(formula) = self.fetch_cell(cell).as_deref().and_then(FormulaCell::of) else {
            return u64::MAX;
        };
        let Some((node, _)) = self
            .parsed_formulas
            .get(cell.sheet as usize)
            .and_then(|f| f.get(formula.f as usize))
        else {
            return u64::MAX;
        };
        let mut sites = Vec::new();
        call_sites(node, kind, &mut sites);
        sites
            .iter()
            .position(|site| std::ptr::eq(*site, kind))
            .map_or(u64::MAX, |p| p as u64)
    }

    /// Formulas run since the model was created (see `Hooks::formulas_run`).
    pub fn chisel_formulas_run(&self) -> u64 {
        self.evaluation.chisel.formulas_run
    }

    /// Sets or clears the host seed of the random functions.
    pub fn chisel_set_seed(&mut self, seed: Option<u64>) {
        self.evaluation.chisel.seed = seed;
    }

    /// The areas anchors tried to spill over since the last call, and
    /// forgets them.
    pub fn chisel_take_wanted(&mut self) -> Vec<(Position, (i32, i32))> {
        let mut wanted: Vec<_> = self.evaluation.chisel.wanted.drain().collect();
        wanted.sort_unstable();
        wanted
    }

    /// Appends a sheet like `insert_sheet` at the end, without evaluating.
    pub fn chisel_append_sheet(&mut self, name: &str, sheet_id: u32) -> Result<(), String> {
        let end = self.workbook.worksheets.len() as u32;
        self.evaluation.chisel.defer_evaluation = true;
        let result = self.insert_sheet(name, end, Some(sheet_id));
        self.evaluation.chisel.defer_evaluation = false;
        result
    }

    /// What the formula at a cell reads, `None` if the cell holds no formula.
    pub fn chisel_formula_deps(&self, sheet: u32, row: i32, column: i32) -> Option<FormulaDeps> {
        let cell = self.fetch_cell(CellReferenceIndex { sheet, row, column })?;
        let formula = FormulaCell::of(&cell)?;
        let (node, _) = self
            .parsed_formulas
            .get(sheet as usize)?
            .get(formula.f as usize)?;
        let mut deps = FormulaDeps {
            anchor: matches!(formula.array, Some((true, _))),
            ..Default::default()
        };
        walk(node, (row, column), &mut deps);
        Some(deps)
    }

    /// The area `(width, height)` a dynamic anchor spills over now, `None`
    /// if the cell is not one.
    pub fn chisel_spill_area(&self, sheet: u32, row: i32, column: i32) -> Option<(i32, i32)> {
        match self
            .fetch_cell(CellReferenceIndex { sheet, row, column })
            .as_deref()
        {
            Some(Cell::ArrayFormula {
                r,
                kind: ArrayKind::Dynamic,
                ..
            }) => Some(*r),
            _ => None,
        }
    }

    /// Brings the anchor order in line with the dynamic anchors there are,
    /// given in natural order, the way `evaluate()` does when it starts.
    pub fn chisel_sync_anchor_order(&mut self, anchors: &[(u32, i32, i32)]) {
        let current: HashSet<CellKey> = anchors.iter().copied().collect();
        let order = &mut self.evaluation.anchor_order;
        order.retain(|anchor| current.contains(&key(*anchor)));
        let known: HashSet<CellKey> = order.iter().map(|a| key(*a)).collect();
        order.extend(
            anchors
                .iter()
                .filter(|a| !known.contains(*a))
                .map(|&(sheet, row, column)| CellReferenceIndex { sheet, row, column }),
        );
    }

    /// The anchor order and, for each of `anchors`, its cell and its own
    /// spill cells as they are now.
    pub fn chisel_snapshot_spills(&self, anchors: &[(u32, i32, i32)]) -> SpillSnapshot {
        let cells = anchors
            .iter()
            .map(|&(sheet, row, column)| {
                let anchor = CellReferenceIndex { sheet, row, column };
                (anchor, self.own_cells(anchor))
            })
            .collect();
        SpillSnapshot {
            anchor_order: self.evaluation.anchor_order.clone(),
            cells,
        }
    }

    /// Puts back what `chisel_snapshot_spills` saw, removing the spill cells
    /// the anchors have written since.
    pub fn chisel_restore_spills(&mut self, snapshot: &SpillSnapshot) {
        for (anchor, saved) in &snapshot.cells {
            let now = self.own_cells(*anchor);
            if let Ok(worksheet) = self.workbook.worksheet_mut(anchor.sheet) {
                for (row, column, _) in now {
                    if (row, column) != (anchor.row, anchor.column) {
                        let _ = worksheet.cell_clear_contents(row, column);
                    }
                }
                for (row, column, cell) in saved {
                    let _ = worksheet.update_cell(*row, *column, cell.clone());
                }
            }
        }
        self.evaluation.anchor_order = snapshot.anchor_order.clone();
    }

    /// The anchor cell and the spill cells of `anchor` within its area.
    fn own_cells(&self, anchor: CellReferenceIndex) -> Vec<Saved> {
        let Some(area) = self.chisel_spill_area(anchor.sheet, anchor.row, anchor.column) else {
            return self
                .fetch_cell(anchor)
                .map(|c| vec![(anchor.row, anchor.column, c.into_owned())])
                .unwrap_or_default();
        };
        let Ok(worksheet) = self.workbook.worksheet(anchor.sheet) else {
            return Vec::new();
        };
        let mut cells = Vec::new();
        for row in anchor.row..anchor.row + area.1 {
            for column in anchor.column..anchor.column + area.0 {
                let Some(cell) = worksheet.cell(row, column) else {
                    continue;
                };
                let own = (row, column) == (anchor.row, anchor.column)
                    || matches!(&*cell, Cell::SpillCell { a, .. } if *a == (anchor.row, anchor.column));
                if own {
                    cells.push((row, column, cell.into_owned()));
                }
            }
        }
        cells
    }

    /// A partial pass: evaluates the formula cells of `order`, in that
    /// order, with the pass machinery of `evaluate()`, every other formula
    /// being taken as evaluated. Returns `false` if the pass had to be
    /// abandoned (a dynamic array contradicted a read): the caller must then
    /// restore the spills and evaluate the whole workbook.
    pub fn chisel_evaluate_cells(&mut self, order: &[(u32, i32, i32)]) -> bool {
        let state = &mut self.evaluation;
        state.cells.clear();
        state.stack.clear();
        state.seen.clear();
        state.seen_ranges.clear();
        state.restart = None;
        state.depth = 0;
        state.unwinding = false;
        state.circular.clear();
        state.in_pass = true;
        state.record_reads = !state.anchor_order.is_empty();
        state.chisel.frontier = Some(order.iter().copied().collect());
        self.clear_variable_stack();
        self.clear_lambdas();
        let mut completed = true;
        for &(sheet, row, column) in order {
            let cell = CellReferenceIndex { sheet, row, column };
            self.evaluation.root = Some(cell);
            self.evaluate_cell(cell);
            if self.evaluation.restart.take().is_some() {
                completed = false;
                break;
            }
        }
        let state = &mut self.evaluation;
        state.in_pass = false;
        state.root = None;
        state.chisel.frontier = None;
        state.cells.clear();
        state.stack.clear();
        state.unwinding = false;
        completed
    }
}
