//! ChiselKit hooks, compiled only with the `chiselkit` feature.
//!
//! This module adds what an incremental driver outside the crate needs and
//! upstream does not offer, without changing how anything evaluates when the
//! feature is off:
//!
//! * the static precedents of a formula cell, read from its parsed formula,
//!   and the references it resolved and the formulas it read when it last ran;
//! * a *partial pass*: `evaluate()` restricted to a set of cells (the
//!   frontier), every other formula being taken as evaluated, with the same
//!   order of roots, the same restarts and the same marking of cycles;
//! * a count of the formulas actually run, taken where a formula runs;
//! * the area a dynamic array tried to spill over, also when it could not;
//! * appending a sheet without evaluating the workbook;
//! * host-keyed randomness for `RAND`, `RANDBETWEEN` and `RANDARRAY`, keyed by
//!   the call site as authored, also inside a `LAMBDA` body.

use std::cell::RefCell;
use std::collections::{HashMap, HashSet};

use crate::calc_result::CalcResult;
use crate::evaluation::{CellKey, CellState, Evaluation, FormulaCell, KeyBuild, Restart};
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
    /// For every formula that ran, the formula cells and anchors its last run
    /// read, in order, each with whether it was a spill cell of the anchor.
    reads: HashMap<CellKey, Vec<(CellKey, bool)>, KeyBuild>,
    /// For every formula run since the last `chisel_take_reads`, the areas
    /// its last run resolved with INDIRECT, OFFSET or a `:` between
    /// expressions.
    resolved: HashMap<CellKey, Vec<Area>, KeyBuild>,
    /// The formulas run since the last `chisel_take_reads`.
    ran: Vec<CellKey>,
    /// Formulas outside the frontier whose run `evaluate()` would have made
    /// by now in this pass (see `chisel_read_outside`).
    walked: HashSet<CellKey, KeyBuild>,
    /// While the anchors of a partial pass run: the place in the anchor order
    /// of the anchor whose turn it is. Anchors outside the frontier placed
    /// before it have run in the pass `evaluate()` would make; the others
    /// have not. `None` once every anchor has had its turn.
    turn: Option<usize>,
    /// The place of every anchor in the anchor order, during the anchors'
    /// turns of a partial pass.
    rank: HashMap<CellKey, usize, KeyBuild>,
    /// Anchors outside the frontier that had their turn early in this pass,
    /// because a formula read them.
    visited: HashSet<CellKey, KeyBuild>,
    /// Anchors outside the frontier that were circular after the last
    /// evaluation, with the area they wanted.
    circular_outside: HashMap<CellKey, (i32, i32), KeyBuild>,
    /// Of those, the ones found circular again in this pass.
    marked_outside: Vec<CellKey>,
    /// Set when the pass found something it cannot reproduce without the
    /// other formulas: the caller evaluates the whole workbook instead.
    abort: bool,
    /// While the formulas after the anchors run in dependency order: a read
    /// that closes a cycle abandons that order (see `chisel_partial_pass`).
    pub(crate) speculating: bool,
    speculation_failed: bool,
    /// For each lambda made in this pass, the call site of each random
    /// function in its body, as `(family, site)`, left to right.
    lambda_sites: HashMap<usize, Vec<(u8, u64)>>,
}

impl Hooks {
    #[inline]
    pub(crate) fn outside_frontier(&self, key: &CellKey) -> bool {
        matches!(&self.frontier, Some(frontier) if !frontier.contains(key))
    }

    /// The state of an anchor outside the frontier of a partial pass: it has
    /// run if `evaluate()` would have run it by now.
    #[inline]
    pub(crate) fn assumed_state(&self, key: &CellKey) -> Option<CellState> {
        if !self.outside_frontier(key) {
            return None;
        }
        let ran = match self.turn {
            None => true,
            Some(turn) => {
                self.visited.contains(key) || self.rank.get(key).is_none_or(|rank| *rank < turn)
            }
        };
        ran.then_some(CellState::Evaluated)
    }

    /// Counts a run of the formula at `key` and forgets what it read before.
    #[inline]
    pub(crate) fn begin_run(&mut self, key: CellKey) {
        self.formulas_run += 1;
        self.reads.insert(key, Vec::new());
        self.resolved.insert(key, Vec::new());
        self.ran.push(key);
    }

    /// A read closed a cycle while formulas ran in dependency order: that
    /// order is abandoned (see `chisel_partial_pass`).
    pub(crate) fn speculation_failed(&mut self) {
        self.speculation_failed = true;
    }
}

/// Puts on record that the formula running now read the formula or anchor
/// at `target`, or, if `spill`, a spill cell of the anchor at `target`.
#[inline]
pub(crate) fn note_read(evaluation: &mut Evaluation, target: CellKey, spill: bool) {
    if let Some(reader) = evaluation.stack.last() {
        let reader = (reader.sheet, reader.row, reader.column);
        if let Some(list) = evaluation.chisel.reads.get_mut(&reader) {
            if list.last() != Some(&(target, spill)) {
                list.push((target, spill));
            }
        }
    }
}

/// Puts on record that the formula running now resolved a reference to the
/// area from `left` to `right`.
#[inline(never)]
pub(crate) fn note_range(
    evaluation: &mut Evaluation,
    left: &CellReferenceIndex,
    right: &CellReferenceIndex,
) {
    if let Some(reader) = evaluation.stack.last() {
        let reader = (reader.sheet, reader.row, reader.column);
        if let Some(list) = evaluation.chisel.resolved.get_mut(&reader) {
            list.push((
                left.sheet,
                left.row.min(right.row),
                left.column.min(right.column),
                left.row.max(right.row),
                left.column.max(right.column),
            ));
        }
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
    /// OFFSET, a range built by `:` from expressions). What it resolved is
    /// recorded when it runs (`chisel_take_reads`).
    pub dynamic: bool,
    /// Depends on the list of sheets: a reference to a sheet that does not
    /// exist, INDIRECT, SHEET or SHEETS.
    pub sheets: bool,
    /// The cell is the anchor of a dynamic array.
    pub anchor: bool,
}

/// What the formulas run since the last call read (`chisel_take_reads`).
#[derive(Default)]
pub struct Reads {
    /// The formula cells and anchors each formula's last run read.
    pub formulas: HashMap<Position, Vec<Position>>,
    /// The areas each formula's last run resolved dynamically.
    pub resolved: HashMap<Position, Vec<Area>>,
}

/// The cells of a partial pass, as they were before it.
pub struct SpillSnapshot {
    anchor_order: Vec<CellReferenceIndex>,
    cells: Vec<(CellReferenceIndex, Vec<Saved>)>,
}

/// The cells a partial pass evaluates, and how.
#[derive(Default)]
pub struct PassPlan {
    /// The dynamic anchors to evaluate. They run first, in the anchor order.
    pub anchors: Vec<Position>,
    /// Other formulas, in dependency order; none of them is expected to be on
    /// a cycle.
    pub ordered: Vec<Position>,
    /// Other formulas, on a cycle or downstream of one, in natural order.
    pub natural: Vec<Position>,
    /// Anchors outside the plan that were circular after the last evaluation,
    /// with the area they wanted. Consulted only when `anchors` is not empty.
    pub circular: Vec<(Position, (i32, i32))>,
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
                Function::Sheet | Function::Sheets | Function::Indirect => deps.sheets = true,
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
        NamedFunctionKind { args, .. } => args.iter().for_each(|a| walk(a, at, deps)),
        ImplicitIntersection { child, .. } | SpillRangeOperator { child } => walk(child, at, deps),
        UnaryKind { right, .. } => walk(right, at, deps),
        // M2 offers no way to define a name or a table, so these evaluate to
        // an error whatever the cells hold.
        DefinedNameKind { .. }
        | TableNameKind(_)
        | BooleanKind(_)
        | NumberKind(_)
        | StringKind(_)
        | ArrayKind(_)
        | NamedVariableKind { .. }
        | ErrorKind(_)
        | ParseErrorKind { .. }
        | EmptyArgKind => {}
    }
}

/// The family of a random function: 0 RAND, 1 RANDBETWEEN, 2 RANDARRAY.
fn family(kind: &Function) -> Option<u8> {
    match kind {
        Function::Rand => Some(0),
        Function::Randbetween => Some(1),
        Function::Randarray => Some(2),
        _ => None,
    }
}

/// The identity of a random function node `kind` with arguments `args`
/// while it runs: its first argument, or for a call without arguments the
/// function itself. A copy of a node has an identity of its own.
fn site_key(kind: &Function, args: &[Node]) -> usize {
    match args.first() {
        Some(first) => first as *const Node as usize,
        None => kind as *const Function as usize,
    }
}

/// The random function nodes in `node`, left to right as written, by
/// identity (see `site_key`) and family.
fn random_sites(node: &Node, found: &mut Vec<(usize, u8)>) {
    use Node::*;
    match node {
        FunctionKind { kind, args } => {
            if let Some(of) = family(kind) {
                found.push((site_key(kind, args), of));
            }
            args.iter().for_each(|a| random_sites(a, found));
        }
        OpRangeKind { left, right }
        | OpIntersectKind { left, right }
        | OpConcatenateKind { left, right }
        | OpSumKind { left, right, .. }
        | OpProductKind { left, right, .. }
        | OpPowerKind { left, right }
        | CompareKind { left, right, .. } => {
            random_sites(left, found);
            random_sites(right, found);
        }
        OpUnionKind(areas) => areas.iter().for_each(|a| random_sites(a, found)),
        LambdaDefKind { body, .. } => random_sites(body, found),
        LambdaCallKind { lambda, args } => {
            random_sites(lambda, found);
            args.iter().for_each(|a| random_sites(a, found));
        }
        NamedFunctionKind { args, .. } => args.iter().for_each(|a| random_sites(a, found)),
        ImplicitIntersection { child, .. } | SpillRangeOperator { child } => {
            random_sites(child, found)
        }
        UnaryKind { right, .. } => random_sites(right, found),
        _ => {}
    }
}

/// The site of the random function node `key` among `sites`, the random
/// function nodes of an authored formula: its family and its ordinal among
/// the calls of the same family.
fn authored_site(sites: &[(usize, u8)], key: usize) -> Option<(u8, u64)> {
    let index = sites.iter().position(|site| site.0 == key)?;
    let of = sites[index].1;
    let ordinal = sites[..index].iter().filter(|site| site.1 == of).count();
    Some((of, ordinal as u64))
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

/// A lambda body being run: the addresses of its random function nodes, left
/// to right, and the authored site of each.
struct Body {
    nodes: Vec<usize>,
    sites: Vec<(u8, u64)>,
}

thread_local! {
    /// The keyed call site drawing now. A random function sets it after its
    /// arguments are evaluated and right before it draws, so nothing else
    /// runs in between.
    static DRAWING: RefCell<Option<Site>> = const { RefCell::new(None) };
    /// The lambda bodies running, innermost last. A lambda runs a copy of its
    /// body, so a call site in it is found by its place in the copy.
    static BODIES: RefCell<Vec<Body>> = const { RefCell::new(Vec::new()) };
    /// The lambdas about to run, innermost last, from the moment their body
    /// is fetched to the moment it runs.
    static PENDING: RefCell<Vec<usize>> = const { RefCell::new(Vec::new()) };
    /// Copies of formula nodes made in this pass to be run in place of their
    /// originals, newest last. One is not taken off when its copy is dropped:
    /// a node allocated later where a copy was cannot be in an older entry
    /// while it lives, and lookups go newest first.
    static COPIES: RefCell<Vec<Body>> = const { RefCell::new(Vec::new()) };
}

/// Starts an evaluation pass: forgets the copies of the last one.
pub(crate) fn begin_pass() {
    DRAWING.with(|d| *d.borrow_mut() = None);
    BODIES.with(|b| b.borrow_mut().clear());
    PENDING.with(|p| p.borrow_mut().clear());
    COPIES.with(|c| c.borrow_mut().clear());
}

/// The next number of the keyed call site drawing, if there is one. The
/// first draw of a site is the keyed value itself; RANDARRAY draws more.
pub(crate) fn host_random() -> Option<f64> {
    DRAWING.with(|site| {
        let mut site = site.borrow_mut();
        let site = site.as_mut()?;
        let x = if site.draws == 0 {
            site.state
        } else {
            mix(site.state, site.draws)
        };
        site.draws += 1;
        Some(unit(x))
    })
}

// The hooks below are called from the functions of a formula's recursion.
// `evaluate()` unwinds a recursion that has used a fixed amount of stack, and
// where it unwinds decides where it enters a cycle and which cells it marks
// `#CIRC!`. So none of them may grow the stack frame of its caller in a debug
// build, where frames are largest and the gate runs: each is one call, out
// of line, with at most six register arguments (references, or plain
// integers), returning at most a flag, and none adds a local, holds a guard
// or moves a value. Where a call still changed the register spills around
// it, it moved to a spot where it does not. A hook that must not return a
// guard keeps its state here instead (`PENDING`, `BODIES`, `COPIES`).
// Compare frames with the pinned crate's after any change to a call site.

/// Puts on record a read of the cell at `cell_reference` by the formula
/// running now, if it holds a formula or is a spill cell.
#[inline(never)]
pub(crate) fn note_lookup(model: &mut Model, cell_reference: &CellReferenceIndex) {
    let target = match model.fetch_cell(*cell_reference).as_deref() {
        Some(Cell::SpillCell { a, .. }) => Some(((cell_reference.sheet, a.0, a.1), true)),
        Some(cell) if FormulaCell::of(cell).is_some() => Some((key(*cell_reference), false)),
        _ => None,
    };
    if let Some((target, spill)) = target {
        note_read(&mut model.evaluation, target, spill);
    }
}

/// A read that closes a cycle while formulas run in dependency order
/// abandons that order (see `chisel_partial_pass`): returns whether it did.
#[inline(never)]
pub(crate) fn speculation_fails(model: &mut Model, cell_reference: &CellReferenceIndex) -> bool {
    if !model.evaluation.chisel.speculating {
        return false;
    }
    model.evaluation.chisel.speculation_failed();
    model.evaluation.restart = Some(Restart::StaleCells(*cell_reference, Vec::new()));
    true
}

/// A formula outside the frontier of a partial pass is taken as evaluated:
/// returns whether the cell is one, after following what its run would read.
#[inline(never)]
pub(crate) fn read_outside(model: &mut Model, cell_reference: &CellReferenceIndex) -> bool {
    if !model
        .evaluation
        .chisel
        .outside_frontier(&key(*cell_reference))
    {
        return false;
    }
    model.chisel_read_outside(*cell_reference);
    true
}

/// The state of the anchor at `anchor` in this pass if `state` has none: as
/// an anchor outside the frontier of a partial pass is assumed to be (see
/// `Hooks`).
#[inline(never)]
pub(crate) fn assume_state(
    model: &Model,
    anchor: &CellReferenceIndex,
    state: &mut Option<CellState>,
) {
    if state.is_none() {
        *state = model.evaluation.chisel.assumed_state(&key(*anchor));
    }
}

/// Counts a run of the formula at `key`.
#[inline(never)]
pub(crate) fn begin_run(model: &mut Model, key: &CellKey) {
    model.evaluation.chisel.begin_run(*key);
}

/// Records the area the anchor at `anchor` tries to spill over.
#[inline(never)]
pub(crate) fn note_wanted(
    model: &mut Model,
    anchor: &CellReferenceIndex,
    width: &i32,
    height: &i32,
) {
    model
        .evaluation
        .chisel
        .wanted
        .insert(key(*anchor), (*width, *height));
}

/// Runs RAND() at the node `kind`, keyed by its call site.
#[inline(never)]
pub(crate) fn rand(
    model: &mut Model,
    kind: &Function,
    args: &[Node],
    cell: CellReferenceIndex,
) -> CalcResult {
    draw_at(model, site_key(kind, args), 0, cell);
    model.fn_rand(args, cell)
}

/// RANDBETWEEN (`family` 1) or RANDARRAY (2) with arguments `args`, evaluated,
/// is about to draw: keys its draws by its call site.
#[inline(never)]
pub(crate) fn arm_site(model: &Model, args: &[Node], cell: &CellReferenceIndex, family: u8) {
    let key = args
        .first()
        .map_or(0, |first| first as *const Node as usize);
    draw_at(model, key, family, *cell);
}

fn draw_at(model: &Model, key: usize, family: u8, cell: CellReferenceIndex) {
    let site = model.evaluation.chisel.seed.map(|seed| {
        let (_, site) = model.call_site(key, family, cell);
        let sheet_id = model
            .workbook
            .worksheets
            .get(cell.sheet as usize)
            .map_or(0, |w| w.sheet_id) as u64;
        let mut state = [sheet_id, cell.row as u64, cell.column as u64, site]
            .iter()
            .fold(seed, |x, word| mix(x, *word));
        if family != 0 {
            state = mix(state, (family as u64) << 32);
        }
        Site { state, draws: 0 }
    });
    DRAWING.with(|drawing| *drawing.borrow_mut() = site);
}

/// Puts on record the reference INDIRECT resolved to.
#[inline(never)]
pub(crate) fn note_reference(
    evaluation: &mut Evaluation,
    parsed: &Result<crate::utils::ParsedReference, String>,
) {
    use crate::utils::ParsedReference;
    match parsed {
        Ok(ParsedReference::CellReference(reference)) => {
            note_range(evaluation, reference, reference)
        }
        Ok(ParsedReference::Range(left, right)) => note_range(evaluation, left, right),
        Err(_) => {}
    }
}

/// Remembers the authored call sites of the random functions in the body of
/// the lambda `id`, made now from `body` in the formula of `cell`.
#[inline(never)]
pub(crate) fn lambda_defined(model: &mut Model, id: usize, body: &Node, cell: &CellReferenceIndex) {
    let cell = *cell;
    let mut nodes = Vec::new();
    random_sites(body, &mut nodes);
    if nodes.is_empty() {
        model.evaluation.chisel.lambda_sites.remove(&id);
        return;
    }
    let sites = nodes
        .iter()
        .map(|(key, of)| model.call_site(*key, *of, cell))
        .collect();
    model.evaluation.chisel.lambda_sites.insert(id, sites);
}

/// The lambda `id` is about to run (see `enter_lambda`).
#[inline(never)]
pub(crate) fn note_lambda(id: &usize) {
    PENDING.with(|pending| pending.borrow_mut().push(*id));
}

/// The lambda noted last will not run after all.
#[inline(never)]
pub(crate) fn drop_lambda() {
    PENDING.with(|pending| pending.borrow_mut().pop());
}

/// Starts running `body`, the copy of the body of the lambda noted last.
/// A random function in a lambda made elsewhere (a defined name) has no
/// site in the formula running it.
#[inline(never)]
pub(crate) fn enter_lambda(model: &Model, body: &Node) {
    let id = PENDING.with(|pending| pending.borrow_mut().pop());
    let mut found = Vec::new();
    random_sites(body, &mut found);
    let known = id.and_then(|id| model.evaluation.chisel.lambda_sites.get(&id));
    let sites = match known {
        Some(sites) if sites.len() == found.len() => sites.clone(),
        _ => found.iter().map(|(_, of)| (*of, u64::MAX)).collect(),
    };
    let nodes = found.iter().map(|(key, _)| *key).collect();
    BODIES.with(|bodies| bodies.borrow_mut().push(Body { nodes, sites }));
}

/// Ends the lambda body entered last.
#[inline(never)]
pub(crate) fn leave_lambda() {
    BODIES.with(|bodies| bodies.borrow_mut().pop());
}

fn key(cell: CellReferenceIndex) -> CellKey {
    (cell.sheet, cell.row, cell.column)
}

fn reference((sheet, row, column): CellKey) -> CellReferenceIndex {
    CellReferenceIndex { sheet, row, column }
}

/// The driver's memory of one partial evaluation, as `RestartLog` in
/// `evaluation.rs` keeps it for `evaluate()`: the facts learned about the
/// anchor order and the anchors marked circular.
struct Log {
    circular: Vec<CellKey>,
    facts: Vec<(CellReferenceIndex, CellReferenceIndex)>,
    restarts: u32,
}

impl Log {
    fn record(
        &mut self,
        restart: &Restart,
        order: &mut Vec<CellReferenceIndex>,
    ) -> Vec<CellReferenceIndex> {
        self.restarts += 1;
        let (anchor, readers) = match restart {
            Restart::StaleRead { anchor, reader } => (*anchor, vec![*reader]),
            Restart::Conflict { anchor, readers } => (*anchor, readers.clone()),
            Restart::SelfContradiction(anchor) => (*anchor, vec![]),
            Restart::StaleCells(..) => return Vec::new(),
        };
        let mut newly_circular = Vec::new();
        if let Restart::SelfContradiction(_) = restart {
            self.mark(anchor, &mut newly_circular);
        }
        for reader in readers {
            if self.circular.contains(&key(anchor)) {
                break;
            }
            if self.circular.contains(&key(reader)) {
                continue;
            }
            self.learn(anchor, reader, order, &mut newly_circular);
        }
        newly_circular
    }

    fn learn(
        &mut self,
        anchor: CellReferenceIndex,
        reader: CellReferenceIndex,
        order: &mut Vec<CellReferenceIndex>,
        newly_circular: &mut Vec<CellReferenceIndex>,
    ) {
        if reader == anchor {
            return;
        }
        let before_anchor = self.reachable(anchor, |a, r| (r, a));
        if before_anchor.contains(&reader) {
            let after_reader = self.reachable(reader, |a, r| (a, r));
            for cell in before_anchor {
                if after_reader.contains(&cell) {
                    self.mark(cell, newly_circular);
                }
            }
            return;
        }
        self.facts.push((anchor, reader));
        let Some(reader_position) = order.iter().position(|c| *c == reader) else {
            return;
        };
        let moved: Vec<CellReferenceIndex> = order[reader_position + 1..]
            .iter()
            .copied()
            .filter(|cell| before_anchor.contains(cell))
            .collect();
        order.retain(|cell| !moved.contains(cell));
        order.splice(reader_position..reader_position, moved);
    }

    fn mark(&mut self, cell: CellReferenceIndex, newly_circular: &mut Vec<CellReferenceIndex>) {
        if self.circular.contains(&key(cell)) {
            return;
        }
        self.circular.push(key(cell));
        newly_circular.push(cell);
        self.facts.retain(|(a, r)| *a != cell && *r != cell);
    }

    fn reachable(
        &self,
        start: CellReferenceIndex,
        edge: fn(
            CellReferenceIndex,
            CellReferenceIndex,
        ) -> (CellReferenceIndex, CellReferenceIndex),
    ) -> Vec<CellReferenceIndex> {
        let mut seen = vec![start];
        let mut todo = vec![start];
        while let Some(cell) = todo.pop() {
            for (a, r) in &self.facts {
                let (from, to) = edge(*a, *r);
                if from == cell && !seen.contains(&to) {
                    seen.push(to);
                    todo.push(to);
                }
            }
        }
        seen
    }
}

/// How one partial pass ended.
enum PassEnd {
    Completed,
    Restart(Restart),
    Abort,
}

impl Model<'_> {
    /// The call site of the random function node `key` of `family` running
    /// in the formula of `cell`: its family and its zero-based ordinal among
    /// the calls of that family as the formula is written, `u64::MAX` when it
    /// is not part of the formula (a name defined elsewhere).
    fn call_site(&self, key: usize, family: u8, cell: CellReferenceIndex) -> (u8, u64) {
        let find = |bodies: &RefCell<Vec<Body>>| {
            bodies.borrow().iter().rev().find_map(|body| {
                let index = body.nodes.iter().position(|n| *n == key)?;
                body.sites.get(index).copied()
            })
        };
        if let Some(site) = BODIES.with(find).or_else(|| COPIES.with(find)) {
            return site;
        }
        let elsewhere = (family, u64::MAX);
        let Some(formula) = self.fetch_cell(cell).as_deref().and_then(FormulaCell::of) else {
            return elsewhere;
        };
        let Some((node, _)) = self
            .parsed_formulas
            .get(cell.sheet as usize)
            .and_then(|f| f.get(formula.f as usize))
        else {
            return elsewhere;
        };
        let mut sites = Vec::new();
        random_sites(node, &mut sites);
        if let Some(site) = authored_site(&sites, key) {
            return site;
        }
        // Not a node of the formula, nor a copy of one put on record: a node
        // of a defined name, or a copy made where no hook sees it. A copy
        // is of the only call of its family the formula has, if it has one.
        let mut named = Vec::new();
        for name in self.parsed_defined_names.values() {
            if let crate::names::ParsedDefinedName::Formula(node) = name {
                random_sites(node, &mut named);
            }
        }
        if named.iter().any(|site| site.0 == key) {
            return elsewhere;
        }
        let mut same = sites.iter().filter(|site| site.1 == family);
        match (same.next(), same.next()) {
            (Some(_), None) => (family, 0),
            _ => elsewhere,
        }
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

    /// What the formulas run since the last call read.
    pub fn chisel_take_reads(&mut self) -> Reads {
        let hooks = &mut self.evaluation.chisel;
        let mut reads = Reads::default();
        for key in hooks.ran.drain(..) {
            if reads.formulas.contains_key(&key) {
                continue;
            }
            let read = hooks.reads.get(&key).map_or_else(Vec::new, |list| {
                list.iter().map(|(target, _)| *target).collect()
            });
            reads.formulas.insert(key, read);
            if let Some(areas) = hooks.resolved.remove(&key) {
                reads.resolved.insert(key, areas);
            }
        }
        hooks.resolved.clear();
        reads
    }

    /// Forgets what the formula at a cell read: it was written.
    pub fn chisel_forget_reads(&mut self, sheet: u32, row: i32, column: i32) {
        self.evaluation.chisel.reads.remove(&(sheet, row, column));
    }

    /// Appends a sheet like `insert_sheet` at the end, without evaluating.
    /// Appending a sheet parses every formula again, and a formula can parse
    /// differently than when it was written (a `:` between two references,
    /// a reference to the new sheet): returns the formula cells whose parsed
    /// formula changed.
    pub fn chisel_append_sheet(
        &mut self,
        name: &str,
        sheet_id: u32,
    ) -> Result<Vec<Position>, String> {
        let end = self.workbook.worksheets.len() as u32;
        let before: Vec<Vec<std::sync::Arc<Node>>> = self
            .parsed_formulas
            .iter()
            .map(|sheet| sheet.iter().map(|(node, _)| node.clone()).collect())
            .collect();
        self.evaluation.chisel.defer_evaluation = true;
        let result = self.insert_sheet(name, end, Some(sheet_id));
        self.evaluation.chisel.defer_evaluation = false;
        result?;
        let mut changed = Vec::new();
        for (sheet, (old, new)) in before.iter().zip(&self.parsed_formulas).enumerate() {
            let formulas: HashSet<i32> = old
                .iter()
                .zip(new)
                .enumerate()
                .filter(|(_, (a, (b, _)))| a != &b)
                .map(|(i, _)| i as i32)
                .collect();
            if formulas.is_empty() {
                continue;
            }
            let worksheet = &self.workbook.worksheets[sheet];
            for (row, column, cell) in worksheet.sheet_data.cells() {
                if FormulaCell::of(&cell).is_some_and(|f| formulas.contains(&f.f)) {
                    changed.push((sheet as u32, row, column));
                }
            }
        }
        Ok(changed)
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

    /// Whether anything is at a position: a value, a formula or a spill cell.
    pub fn chisel_occupied(&self, sheet: u32, row: i32, column: i32) -> bool {
        !matches!(
            self.fetch_cell(CellReferenceIndex { sheet, row, column })
                .as_deref(),
            None | Some(Cell::EmptyCell { .. })
        )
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
                .map(|a| reference(*a)),
        );
    }

    /// The anchor order and, for each of `cells`, the cell and, for an
    /// anchor, its own spill cells, as they are now.
    pub fn chisel_snapshot(&self, cells: &[(u32, i32, i32)]) -> SpillSnapshot {
        SpillSnapshot {
            anchor_order: self.evaluation.anchor_order.clone(),
            cells: cells
                .iter()
                .map(|c| (reference(*c), self.own_cells(reference(*c))))
                .collect(),
        }
    }

    /// Puts back what `chisel_snapshot` saw, removing the spill cells the
    /// cells have written since.
    pub fn chisel_restore(&mut self, snapshot: &SpillSnapshot) {
        self.restore_cells(&snapshot.cells);
        self.evaluation.anchor_order = snapshot.anchor_order.clone();
    }

    fn restore_cells(&mut self, cells: &[(CellReferenceIndex, Vec<Saved>)]) {
        for (anchor, saved) in cells {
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
    }

    /// The cell at `anchor` and, if it is a dynamic anchor, its spill cells
    /// within its area.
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

    /// Called when a formula outside the frontier of a partial pass is read
    /// while the anchors have their turns, or at the turn of a circular anchor
    /// outside the frontier. `evaluate()` would run that formula now, and
    /// with it what it reads, as it read it last time since nothing it reads
    /// changed. That run can read a spill cell of an anchor that has not had
    /// its turn, which restarts the pass with that anchor first; it can read
    /// an anchor, which then has its turn early; and a circular anchor having
    /// its turn tries to spill again (`replay_circular`). The formulas are
    /// not run: what they read is followed in the order it was read.
    pub(crate) fn chisel_read_outside(&mut self, cell: CellReferenceIndex) {
        if self.evaluation.chisel.turn.is_none() {
            return;
        }
        if !self.evaluation.chisel.walked.insert(key(cell)) {
            return;
        }
        // `(formula, next read)`, the formula being followed last.
        let mut stack: Vec<(CellKey, usize)> = vec![(key(cell), 0)];
        while let Some((formula, next)) = stack.pop() {
            let read = self
                .evaluation
                .chisel
                .reads
                .get(&formula)
                .and_then(|list| list.get(next))
                .copied();
            let Some((target, spill)) = read else {
                // Done with what it reads: an anchor now tries to spill.
                if self.evaluation.chisel.rank.contains_key(&formula) {
                    self.evaluation.chisel.visited.insert(formula);
                    let circular = self
                        .evaluation
                        .chisel
                        .circular_outside
                        .get(&formula)
                        .copied();
                    if let Some(area) = circular {
                        self.replay_circular(reference(formula), area);
                        if self.evaluation.restart.is_some() {
                            return;
                        }
                    }
                }
                continue;
            };
            stack.push((formula, next + 1));
            let hooks = &self.evaluation.chisel;
            if !hooks.outside_frontier(&target) {
                continue;
            }
            if spill {
                if hooks.assumed_state(&target).is_none() {
                    let reader = self.evaluation.root.unwrap_or(cell);
                    self.evaluation.restart = Some(Restart::StaleRead {
                        anchor: reference(target),
                        reader,
                    });
                    return;
                }
            } else if self.evaluation.chisel.walked.insert(target) {
                stack.push((target, 0));
            }
        }
    }

    /// The turn of an anchor outside the frontier that was circular, with
    /// unchanged inputs: in `evaluate()` it would run, find its area free and
    /// try to spill over cells its own inputs read. A formula that read one
    /// of those cells as empty earlier in this pass restarts it, with the
    /// anchor first; if none did, it is circular again. If something is in
    /// its area now, its result changes: the pass cannot go on without it.
    fn replay_circular(&mut self, anchor: CellReferenceIndex, (width, height): (i32, i32)) {
        let positions: Vec<CellKey> = (anchor.row..anchor.row + height)
            .flat_map(|r| (anchor.column..anchor.column + width).map(move |c| (anchor.sheet, r, c)))
            .filter(|&(_, r, c)| (r, c) != (anchor.row, anchor.column))
            .collect();
        if positions
            .iter()
            .any(|&(sheet, row, column)| self.chisel_occupied(sheet, row, column))
        {
            self.evaluation.chisel.abort = true;
            self.evaluation.restart = Some(Restart::StaleCells(anchor, Vec::new()));
            return;
        }
        let state = &self.evaluation;
        let mut readers: Vec<CellReferenceIndex> = Vec::new();
        for p in &positions {
            let roots = state
                .seen
                .get(p)
                .and_then(|record| record.empty)
                .into_iter()
                .chain(
                    state
                        .seen_ranges
                        .iter()
                        .filter(|range| {
                            range.sheet == p.0
                                && (range.row1..=range.row2).contains(&p.1)
                                && (range.column1..=range.column2).contains(&p.2)
                        })
                        .map(|range| range.root),
                );
            for root in roots {
                if root != anchor && !readers.contains(&root) {
                    readers.push(root);
                }
            }
        }
        if readers.is_empty() {
            self.evaluation.circular.insert(key(anchor));
            self.evaluation.chisel.marked_outside.push(key(anchor));
        } else {
            self.evaluation.restart = Some(Restart::Conflict { anchor, readers });
        }
    }

    /// A partial pass: what `evaluate()` does to the cells of `plan`, every
    /// other formula being taken as already evaluated in the pass. Anchors run
    /// first, in the anchor order, then the other formulas; a pass that must
    /// be abandoned starts again, learning the anchor order as `evaluate()`
    /// does. Returns `false` if the pass met something only the whole
    /// workbook can settle: the caller must then restore the snapshot it took
    /// and call `evaluate()`.
    ///
    /// The formulas after the anchors cannot restart the pass, and their
    /// results do not depend on their order unless they form a cycle, where
    /// the cell the recursion enters first decides what is marked. So those
    /// expected to be off any cycle run in dependency order, which keeps the
    /// recursion shallow, and the rest in natural order, as `evaluate()` runs
    /// them. If a read closes a cycle during the dependency order, the formulas
    /// still in progress are abandoned and everything not yet evaluated runs in
    /// natural order: what completed before read no cycle and is the same in
    /// any order.
    pub fn chisel_partial_pass(&mut self, plan: &PassPlan) -> bool {
        begin_pass();
        let frontier: HashSet<CellKey, KeyBuild> = plan
            .anchors
            .iter()
            .chain(&plan.ordered)
            .chain(&plan.natural)
            .copied()
            .collect();
        let anchors: HashSet<CellKey> = plan.anchors.iter().copied().collect();
        let mut spills_before: Vec<(CellReferenceIndex, Vec<Saved>)> = plan
            .anchors
            .iter()
            .map(|a| (reference(*a), self.own_cells(reference(*a))))
            .collect();
        {
            let hooks = &mut self.evaluation.chisel;
            hooks.frontier = Some(frontier);
            hooks.abort = false;
            hooks.circular_outside = if plan.anchors.is_empty() {
                HashMap::default()
            } else {
                plan.circular
                    .iter()
                    .filter(|(a, _)| !anchors.contains(a))
                    .copied()
                    .collect()
            };
        }
        let mut log = Log {
            circular: Vec::new(),
            facts: Vec::new(),
            restarts: 0,
        };
        let limit = 8 * (plan.anchors.len() + plan.circular.len() + 2).pow(2);
        let completed = loop {
            let end = self.partial_pass_once(plan, &anchors, &log.circular);
            let marked_outside = std::mem::take(&mut self.evaluation.chisel.marked_outside);
            for anchor in marked_outside {
                log.mark(reference(anchor), &mut Vec::new());
            }
            match end {
                PassEnd::Completed => break true,
                PassEnd::Abort => break false,
                PassEnd::Restart(restart) => {
                    if log.restarts as usize >= limit {
                        break false;
                    }
                    let marked = log.record(&restart, &mut self.evaluation.anchor_order);
                    for (anchor, cells) in &mut spills_before {
                        cells.retain(|(row, column, cell)| {
                            let position = (anchor.sheet, *row, *column);
                            let dropped = match &restart {
                                Restart::StaleCells(_, dropped) => dropped.contains(&position),
                                _ => false,
                            };
                            let of_marked =
                                matches!(cell, Cell::SpillCell { .. }) && marked.contains(anchor);
                            !dropped && !of_marked
                        });
                    }
                    self.restore_cells(&spills_before);
                }
            }
        };
        let state = &mut self.evaluation;
        state.in_pass = false;
        state.root = None;
        state.cells.clear();
        state.stack.clear();
        state.depth = 0;
        state.unwinding = false;
        state.restart = None;
        let hooks = &mut state.chisel;
        hooks.frontier = None;
        hooks.turn = None;
        hooks.rank.clear();
        hooks.visited.clear();
        hooks.walked.clear();
        hooks.circular_outside.clear();
        hooks.speculating = false;
        hooks.speculation_failed = false;
        completed && !hooks.abort
    }

    fn partial_pass_once(
        &mut self,
        plan: &PassPlan,
        anchors: &HashSet<CellKey>,
        circular: &[CellKey],
    ) -> PassEnd {
        let state = &mut self.evaluation;
        state.cells.clear();
        state.stack.clear();
        state.seen.clear();
        state.seen_ranges.clear();
        state.restart = None;
        state.depth = 0;
        state.unwinding = false;
        state.circular = circular.iter().copied().collect();
        state.in_pass = true;
        state.record_reads = !state.anchor_order.is_empty();
        state.chisel.visited.clear();
        state.chisel.walked.clear();
        state.chisel.speculating = false;
        state.chisel.speculation_failed = false;
        self.clear_variable_stack();
        self.clear_lambdas();

        if !plan.anchors.is_empty() {
            let rank: HashMap<CellKey, usize, KeyBuild> = self
                .evaluation
                .anchor_order
                .iter()
                .enumerate()
                .map(|(i, a)| (key(*a), i))
                .collect();
            let mut turns: Vec<(usize, CellKey)> = plan
                .anchors
                .iter()
                .chain(self.evaluation.chisel.circular_outside.keys())
                .map(|a| (rank.get(a).copied().unwrap_or(usize::MAX), *a))
                .collect();
            turns.sort_unstable();
            self.evaluation.chisel.rank = rank;
            for (turn, anchor) in turns {
                self.evaluation.chisel.turn = Some(turn);
                if anchors.contains(&anchor) {
                    self.evaluation.root = Some(reference(anchor));
                    self.evaluate_cell(reference(anchor));
                } else {
                    self.evaluation.root = Some(reference(anchor));
                    self.chisel_read_outside(reference(anchor));
                }
                if let Some(end) = self.pass_interrupted() {
                    return end;
                }
            }
            self.evaluation.chisel.turn = None;
            self.evaluation.chisel.rank.clear();
        }

        self.evaluation.chisel.speculating = true;
        let mut natural: Option<Vec<Position>> = None;
        for &cell in &plan.ordered {
            self.evaluation.root = Some(reference(cell));
            self.evaluate_cell(reference(cell));
            if self.evaluation.restart.is_some() && self.evaluation.chisel.speculation_failed {
                let state = &mut self.evaluation;
                state.restart = None;
                state.stack.clear();
                state.depth = 0;
                state.unwinding = false;
                state.cells.retain(|_, s| *s == CellState::Evaluated);
                let mut rest: Vec<Position> = plan
                    .ordered
                    .iter()
                    .chain(&plan.natural)
                    .filter(|c| !state.cells.contains_key(*c))
                    .copied()
                    .collect();
                rest.sort_unstable();
                natural = Some(rest);
                break;
            }
            if let Some(end) = self.pass_interrupted() {
                return end;
            }
        }
        self.evaluation.chisel.speculating = false;
        for &cell in natural.as_deref().unwrap_or(&plan.natural) {
            self.evaluation.root = Some(reference(cell));
            self.evaluate_cell(reference(cell));
            if let Some(end) = self.pass_interrupted() {
                return end;
            }
        }
        PassEnd::Completed
    }

    /// How the pass ends if the cell just evaluated interrupted it. Only an
    /// anchor's turn can restart a pass; anything else, or a need for the
    /// whole workbook, abandons the partial pass.
    fn pass_interrupted(&mut self) -> Option<PassEnd> {
        let restart = self.evaluation.restart.take()?;
        if self.evaluation.chisel.abort || self.evaluation.chisel.turn.is_none() {
            return Some(PassEnd::Abort);
        }
        Some(PassEnd::Restart(restart))
    }
}

/// A formula as the driver's eligibility analysis sees it: references
/// resolved to absolute positions, functions by name.
#[derive(Clone, Debug, PartialEq)]
pub enum Expr {
    Number(f64),
    Text(String),
    Boolean(bool),
    /// A name that is not a cell: a LET or LAMBDA variable, a defined name.
    Name(String),
    /// A cell; `sheet` is `None` when the sheet does not exist.
    Cell {
        sheet: Option<u32>,
        row: i32,
        column: i32,
    },
    /// The range between two cells of one sheet, corners as written; `sheet`
    /// is `None` when no single existing sheet holds both.
    Range {
        sheet: Option<u32>,
        from: (i32, i32),
        to: (i32, i32),
    },
    /// `:` between expressions that are not both plain cells.
    Span(Box<Expr>, Box<Expr>),
    /// A function call, by its name without the `_xlfn.` prefixes.
    Call(String, Vec<Expr>),
    /// `+ - * / = <> < > <= >= & ^`.
    Binary(&'static str, Box<Expr>, Box<Expr>),
    /// Unary minus.
    Negate(Box<Expr>),
    /// Anything else, with its operands.
    Other(Vec<Expr>),
}

fn function_name(kind: &Function) -> String {
    let mut name = kind.to_xlsx_string();
    while let Some(rest) = name
        .strip_prefix("_xlfn.")
        .or_else(|| name.strip_prefix("_xlws."))
    {
        name = rest.to_string();
    }
    name.to_uppercase()
}

/// `node`, parsed in the cell at `at`, as an [`Expr`].
pub fn expr_of(node: &Node, at: (i32, i32)) -> Expr {
    use Node::*;
    let (row, column) = at;
    let boxed = |n: &Node| Box::new(expr_of(n, at));
    let all = |nodes: &[Node]| nodes.iter().map(|n| expr_of(n, at)).collect::<Vec<_>>();
    match node {
        BooleanKind(b) => Expr::Boolean(*b),
        NumberKind(n) => Expr::Number(*n),
        StringKind(s) => Expr::Text(s.clone()),
        ReferenceKind {
            sheet_index,
            absolute_row,
            absolute_column,
            row: r,
            column: c,
            ..
        } => Expr::Cell {
            sheet: Some(*sheet_index),
            row: place(*r, *absolute_row, row),
            column: place(*c, *absolute_column, column),
        },
        WrongReferenceKind {
            absolute_row,
            absolute_column,
            row: r,
            column: c,
            ..
        } => Expr::Cell {
            sheet: None,
            row: place(*r, *absolute_row, row),
            column: place(*c, *absolute_column, column),
        },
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
        } => Expr::Range {
            sheet: Some(*sheet_index),
            from: (
                place(*row1, *absolute_row1, row),
                place(*column1, *absolute_column1, column),
            ),
            to: (
                place(*row2, *absolute_row2, row),
                place(*column2, *absolute_column2, column),
            ),
        },
        WrongRangeKind {
            absolute_row1,
            absolute_column1,
            row1,
            column1,
            absolute_row2,
            absolute_column2,
            row2,
            column2,
            ..
        } => Expr::Range {
            sheet: None,
            from: (
                place(*row1, *absolute_row1, row),
                place(*column1, *absolute_column1, column),
            ),
            to: (
                place(*row2, *absolute_row2, row),
                place(*column2, *absolute_column2, column),
            ),
        },
        OpRangeKind { left, right } => {
            let (l, r) = (expr_of(left, at), expr_of(right, at));
            let named = |n: &Node| match n {
                ReferenceKind { sheet_name, .. } => sheet_name.is_some(),
                _ => true,
            };
            match (&l, &r) {
                (
                    Expr::Cell {
                        sheet: s1,
                        row: r1,
                        column: c1,
                    },
                    Expr::Cell {
                        sheet: s2,
                        row: r2,
                        column: c2,
                    },
                ) => {
                    let s2 = if named(right) { *s2 } else { *s1 };
                    Expr::Range {
                        sheet: if *s1 == s2 { *s1 } else { None },
                        from: (*r1, *c1),
                        to: (*r2, *c2),
                    }
                }
                _ => Expr::Span(Box::new(l), Box::new(r)),
            }
        }
        OpSumKind { kind, left, right } => Expr::Binary(
            match kind {
                crate::expressions::token::OpSum::Add => "+",
                crate::expressions::token::OpSum::Minus => "-",
            },
            boxed(left),
            boxed(right),
        ),
        OpProductKind { kind, left, right } => Expr::Binary(
            match kind {
                crate::expressions::token::OpProduct::Times => "*",
                crate::expressions::token::OpProduct::Divide => "/",
            },
            boxed(left),
            boxed(right),
        ),
        CompareKind { kind, left, right } => {
            use crate::expressions::token::OpCompare::*;
            Expr::Binary(
                match kind {
                    LessThan => "<",
                    GreaterThan => ">",
                    Equal => "=",
                    LessOrEqualThan => "<=",
                    GreaterOrEqualThan => ">=",
                    NonEqual => "<>",
                },
                boxed(left),
                boxed(right),
            )
        }
        OpConcatenateKind { left, right } => Expr::Binary("&", boxed(left), boxed(right)),
        OpPowerKind { left, right } => Expr::Binary("^", boxed(left), boxed(right)),
        OpIntersectKind { left, right } => Expr::Other(vec![expr_of(left, at), expr_of(right, at)]),
        OpUnionKind(areas) => Expr::Other(all(areas)),
        FunctionKind { kind, args } => Expr::Call(function_name(kind), all(args)),
        NamedFunctionKind { name, args, .. } => Expr::Call(name.to_uppercase(), all(args)),
        LambdaDefKind { body, .. } => Expr::Other(vec![expr_of(body, at)]),
        LambdaCallKind { lambda, args } => {
            let mut operands = vec![expr_of(lambda, at)];
            operands.extend(all(args));
            Expr::Other(operands)
        }
        UnaryKind { kind, right } => match kind {
            crate::expressions::token::OpUnary::Minus => Expr::Negate(boxed(right)),
            crate::expressions::token::OpUnary::Percentage => Expr::Other(vec![expr_of(right, at)]),
        },
        ImplicitIntersection { child, .. } | SpillRangeOperator { child } => expr_of(child, at),
        DefinedNameKind { name, .. } | NamedVariableKind { name, .. } => Expr::Name(name.clone()),
        TableNameKind(name) => Expr::Name(name.clone()),
        ArrayKind(_) | ErrorKind(_) | ParseErrorKind { .. } | EmptyArgKind => {
            Expr::Other(Vec::new())
        }
    }
}

impl Model<'_> {
    /// Whether `input` written to a cell makes a formula, and its text
    /// without the prefix if so.
    pub fn chisel_formula_text<'b>(&self, input: &'b str) -> Option<&'b str> {
        if input.starts_with('\'') {
            return None;
        }
        self.formula_without_prefix(input)
    }

    /// `input`, a formula as [`Model::chisel_formula_text`] finds it, parsed
    /// as if written to `(sheet, row, column)` of a workbook whose sheets are
    /// `sheets`, the way `set_user_input` parses it.
    pub fn chisel_parse(
        &self,
        formula: &str,
        sheets: &[String],
        sheet: u32,
        row: i32,
        column: i32,
    ) -> Expr {
        let mut parser = crate::expressions::parser::new_parser_english(
            sheets.to_vec(),
            Vec::new(),
            self.workbook.tables.clone(),
        );
        let context = crate::expressions::types::CellReferenceRC {
            sheet: sheets.get(sheet as usize).cloned().unwrap_or_default(),
            row,
            column,
        };
        let mut node = parser.parse(formula, &context);
        if let Node::ParseErrorKind { .. } = node {
            let retry = parser.parse(&format!("{formula})"), &context);
            if !matches!(retry, Node::ParseErrorKind { .. }) {
                node = retry;
            }
        }
        expr_of(&node, (row, column))
    }

    /// Every spill cell of the workbook, with the anchor it belongs to:
    /// `((sheet, row, column), (anchor row, anchor column))`.
    pub fn chisel_spill_cells(&self) -> Vec<(Position, (i32, i32))> {
        let mut found = Vec::new();
        for (sheet, worksheet) in self.workbook.worksheets.iter().enumerate() {
            for (row, column, cell) in worksheet.sheet_data.cells() {
                if let Cell::SpillCell { a, .. } = &*cell {
                    found.push(((sheet as u32, row, column), *a));
                }
            }
        }
        found
    }
}

/// The arguments `first`, `second` and `third` of a call, at most three, as
/// `enter_copy` takes them: one of them `NONE` is no argument.
pub(crate) const fn picks(first: u8, second: u8, third: u8) -> u32 {
    first as u32 | (second as u32) << 8 | (third as u32) << 16
}

/// No argument (see `picks`).
pub(crate) const NONE: u8 = u8::MAX;

/// The random function nodes of `copies`, copies of the arguments `picks`
/// (see `picks`) of `args` made to be run in their place, take the call sites
/// of the originals. An argument out of range is absent.
#[inline(never)]
pub(crate) fn enter_copy<C: AsRef<[Node]> + ?Sized>(
    model: &Model,
    cell: &CellReferenceIndex,
    args: &[Node],
    picks: u32,
    copies: &C,
) {
    let originals: Vec<&Node> = [picks & 0xff, (picks >> 8) & 0xff, (picks >> 16) & 0xff]
        .iter()
        .filter(|i| **i != NONE as u32)
        .filter_map(|i| args.get(*i as usize))
        .collect();
    copied(model, *cell, &originals, copies.as_ref());
}

/// `enter_copy` of all of `args`.
#[inline(never)]
pub(crate) fn enter_copy_all<C: AsRef<[Node]> + ?Sized>(
    model: &Model,
    cell: &CellReferenceIndex,
    args: &[Node],
    copies: &C,
) {
    let originals: Vec<&Node> = args.iter().collect();
    copied(model, *cell, &originals, copies.as_ref());
}

/// `enter_copy` with the originals given one by one.
#[inline(never)]
pub(crate) fn enter_copy_of<C: AsRef<[Node]> + ?Sized>(
    model: &Model,
    cell: &CellReferenceIndex,
    first: &Node,
    second: &Node,
    third: &Node,
    copies: &C,
) {
    copied(model, *cell, &[first, second, third], copies.as_ref());
}

fn copied(model: &Model, cell: CellReferenceIndex, originals: &[&Node], copies: &[Node]) {
    let mut from = Vec::new();
    let mut to = Vec::new();
    for original in originals {
        random_sites(original, &mut from);
    }
    for copy in copies {
        random_sites(copy, &mut to);
    }
    if from.is_empty() || from.len() != to.len() {
        return;
    }
    let sites = from
        .iter()
        .map(|(key, of)| model.call_site(*key, *of, cell))
        .collect();
    let nodes = to.iter().map(|(key, _)| *key).collect();
    COPIES.with(|copies| copies.borrow_mut().push(Body { nodes, sites }));
}
