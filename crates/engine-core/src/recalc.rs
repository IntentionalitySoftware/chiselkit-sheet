//! Milestone 5 recalculation: deterministic cycles and keyed draws.
//!
//! IronCalc's unmodified `Model::evaluate()` still computes every value. What
//! engine-core adds around it:
//!
//! * **Static cycles.** Every member of a cycle of M3's static integrity
//!   graph (the same graph `verify_integrity` reports) is pinned to `#CIRC!`
//!   before the evaluation: for the evaluation only, its cell points at a
//!   formula that is the `#CIRC!` error constant, and afterwards at its own
//!   formula again. The authored formula, its metadata and the journal never
//!   change. Every other cell is computed by IronCalc from the pinned values,
//!   so `IFERROR(member, 42)` outside the cycle is 42.
//! * **Executed loops.** With the static cycles cut, the only loops left are
//!   closed through a value read of an `INDIRECT`/`OFFSET` destination.
//!   IronCalc's evaluation is the demand-driven traversal: it evaluates the
//!   roots in order, follows the arguments it evaluates, and pins every
//!   formula from the re-entered one through the reader on its logical stack.
//!   The recursion is bounded by a number of formulas, never by stack bytes,
//!   so the logical path does not depend on the build, the host or the tier.
//! * **Keyed draws.** RAND, RANDBETWEEN and RANDARRAY draw per cell, keyed by
//!   the seed, the transaction number, the stable sheet ID and the position.
//!   The evaluation that produces the stored values starts every cell's draw
//!   ordinal at 1.
//!
//! Natively the evaluation runs on its own thread with a stack sized for the
//! bounded recursion; WebAssembly links a stack of the same budget.

use std::sync::Arc;

use engine_base::expressions::parser::static_analysis::StaticResult;
use engine_base::expressions::parser::Node;
use engine_base::expressions::token::Error;
use engine_base::types::Cell;
use engine_base::{host_entropy, mock_time, Model};

use crate::integrity::StaticGraph;
use crate::Key;

/// How many formulas deep IronCalc's recursion may go before it unwinds and
/// replays: a count of formulas, the same on every build and host. Each
/// formula on the recursion costs stack in proportion to its syntactic
/// nesting, and a WebAssembly host's own stack (V8 in Node and workerd)
/// holds about a thousand nested evaluation levels. So the count is the
/// level budget over the deepest formula's levels, at most this many.
const MAX_FORMULA_DEPTH: usize = 512;

/// Nested evaluation levels the recursion may hold, about half of what the
/// smallest measured host stack (V8: ~975 levels of `ABS(` chains) allows.
const LEVEL_BUDGET: usize = 500;

/// Nesting assumed for an imported workbook, whose formulas were not
/// admitted: the admission limit.
pub(crate) const IMPORTED_NESTING: u32 = crate::capability::MAX_NESTING;

/// The formula depth for a workbook whose deepest formula (plus the deepest
/// name it can expand) nests `nesting` levels.
pub(crate) fn formula_depth(nesting: u32) -> usize {
    (LEVEL_BUDGET / (nesting as usize + 2)).clamp(1, MAX_FORMULA_DEPTH)
}

/// Native stack for the evaluation thread.
#[cfg(not(target_arch = "wasm32"))]
const EVALUATION_STACK: usize = 1 << 30;

/// The members of every static cycle, sorted.
pub(crate) fn static_members(model: &Model<'static>) -> Vec<Key> {
    let mut members: Vec<Key> = StaticGraph::build(model).cycles().into_iter().flatten().collect();
    members.sort_unstable();
    members
}

fn formula_index(cell: &mut Cell) -> Option<&mut i32> {
    match cell {
        Cell::CellFormula { f, .. } | Cell::ArrayFormula { f, .. } => Some(f),
        _ => None,
    }
}

/// Points each pinned cell at a `#CIRC!` constant formula appended to its
/// sheet; returns what to restore.
fn pin(model: &mut Model<'static>, members: &[Key]) -> Vec<(Key, i32)> {
    let mut sentinels: Vec<Option<i32>> = vec![None; model.workbook.worksheets.len()];
    let mut saved = Vec::with_capacity(members.len());
    for &(sheet, row, col) in members {
        let s = sheet as usize;
        let sentinel = *sentinels[s].get_or_insert_with(|| {
            let parsed = &mut model.parsed_formulas[s];
            parsed.push((Arc::new(Node::ErrorKind(Error::CIRC)), StaticResult::Scalar));
            model.workbook.worksheets[s]
                .shared_formulas
                .push("#CIRC!".to_string());
            parsed.len() as i32 - 1
        });
        let cell = model.workbook.worksheets[s].sheet_data.cell_mut(row, col);
        if let Some(f) = cell.and_then(formula_index) {
            saved.push(((sheet, row, col), *f));
            *f = sentinel;
        }
    }
    saved
}

fn unpin(model: &mut Model<'static>, saved: Vec<(Key, i32)>) {
    let mut sheets: Vec<usize> = Vec::new();
    for ((sheet, row, col), original) in saved {
        let s = sheet as usize;
        if let Some(f) = model.workbook.worksheets[s]
            .sheet_data
            .cell_mut(row, col)
            .and_then(formula_index)
        {
            *f = original;
        }
        if !sheets.contains(&s) {
            sheets.push(s);
        }
    }
    for s in sheets {
        model.parsed_formulas[s].pop();
        model.workbook.worksheets[s].shared_formulas.pop();
    }
}

/// The host inputs of one recalculation.
#[derive(Clone)]
pub(crate) struct Host {
    pub clock_ms: i64,
    pub seed: u64,
    pub tx: u64,
    pub ids: Vec<u32>,
    /// The deepest syntactic nesting a formula evaluation can reach.
    pub nesting: u32,
}

/// Recalculates the whole workbook with M5 semantics.
pub(crate) fn recalculate(model: &mut Model<'static>, host: &Host) {
    let members = static_members(model);
    let saved = pin(model, &members);
    model.set_max_evaluation_depth(formula_depth(host.nesting));
    model.set_max_evaluation_stack(usize::MAX);
    on_evaluation_stack(model, host);
    unpin(model, saved);
}

fn evaluate(model: &mut Model<'static>, host: &Host) {
    let clock = mock_time::get_milliseconds_since_epoch();
    mock_time::set_mock_time(host.clock_ms);
    host_entropy::install_key(host.seed, host.tx, &host.ids);
    model.evaluate();
    // A first evaluation that drew may have drawn in a pass or a run it then
    // abandoned (a spill restart). The anchor order it learned is kept, so a
    // second, fresh evaluation runs every formula once.
    if host_entropy::restart_draws() > 0 {
        model.evaluate();
    }
    host_entropy::remove_key();
    mock_time::set_mock_time(clock);
}

#[cfg(not(target_arch = "wasm32"))]
fn on_evaluation_stack(model: &mut Model<'static>, host: &Host) {
    std::thread::scope(|scope| {
        std::thread::Builder::new()
            .name("engine-core evaluation".into())
            .stack_size(EVALUATION_STACK)
            .spawn_scoped(scope, || evaluate(model, host))
            .expect("evaluation thread")
            .join()
            .unwrap_or_else(|panic| std::panic::resume_unwind(panic))
    })
}

#[cfg(target_arch = "wasm32")]
fn on_evaluation_stack(model: &mut Model<'static>, host: &Host) {
    evaluate(model, host)
}
