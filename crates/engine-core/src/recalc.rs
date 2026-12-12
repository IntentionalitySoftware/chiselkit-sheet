//! Milestone 5 recalculation: deterministic cycles and keyed draws.
//!
//! IronCalc's `Model::evaluate()`, with the M5-EVAL-1 patch, computes every
//! value. What engine-core adds around it:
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
//!   roots in stable sheet ID order, follows the arguments it evaluates, and
//!   pins every formula from the re-entered one through the reader on its
//!   logical stack; a read of a formula already pinned is just `#CIRC!`. A
//!   formula replayed after an unwind runs again, so the recursion limit,
//!   a number of formulas, changes how much stack is used, never a result.
//! * **Keyed draws.** RAND, RANDBETWEEN and RANDARRAY draw per cell, keyed by
//!   the seed, the transaction number, the stable sheet ID and the position.
//!   Every run of a formula starts its draw ordinal at 1 (M5-EVAL-1).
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
    let mut members: Vec<Key> = StaticGraph::build(model)
        .cycles()
        .into_iter()
        .flatten()
        .collect();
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
            model.pinned_formulas.insert((sheet, row, col), *f);
            *f = sentinel;
        }
    }
    saved
}

fn unpin(model: &mut Model<'static>, saved: Vec<(Key, i32)>) {
    model.pinned_formulas.clear();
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
    mock_time::set_mock_time(target_clock(host.clock_ms));
    host_entropy::install_key(host.seed, host.tx, &host.ids);
    // Every run of a formula, including one replayed after an unwind or a
    // restarted pass, starts its draws from the first (`begin_run`).
    model.evaluate();
    host_entropy::remove_key();
    mock_time::set_mock_time(clock);
}

/// The clock IronCalc's native time backend must read so that NOW and TODAY
/// give, at `clock_ms`, what pristine IronCalc gives on this target.
///
/// Natively that is `clock_ms` itself. Pristine wasm reads the civil time
/// of the instant through `Intl.DateTimeFormat`: the second containing it
/// (rounded down, also before 1970, where the native backend's division
/// rounds toward zero), and for a year at or before 0 its era year, which
/// counts back from 1 BC and which pristine then reads as a year AD. The
/// backend divides by 1000 and counts days from 0001-01-01, so the clock
/// moves to the whole second and the date to that AD year.
fn target_clock(clock_ms: i64) -> i64 {
    if !cfg!(target_arch = "wasm32") {
        return clock_ms;
    }
    let seconds = clock_ms.div_euclid(1000);
    let (days, time) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    let (year, month, day) = civil_from_days(days);
    let days = if year <= 0 {
        // Pristine wasm's own day count (tz/browser_tz.rs) of the era year.
        let y = -year;
        const MONTH_STARTS: [i64; 12] = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
        let era = 1 - year;
        let leap = month > 2 && era % 4 == 0 && (era % 100 != 0 || era % 400 == 0);
        let from_ce = 365 * y + y / 4 - y / 100
            + y / 400
            + MONTH_STARTS[(month - 1) as usize]
            + leap as i64
            + day;
        from_ce - DAYS_FROM_CE_TO_1970
    } else {
        days
    };
    (days * 86_400 + time).saturating_mul(1000)
}

/// Days from 0000-12-31 (day 0 of `num_days_from_ce`) to 1970-01-01.
const DAYS_FROM_CE_TO_1970: i64 = 719_163;

/// The proleptic Gregorian `(year, month, day)` of a day count from
/// 1970-01-01 (Howard Hinnant's `civil_from_days`).
fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + (month <= 2) as i64;
    (year, month, day)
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn civil_dates() {
        assert_eq!(civil_from_days(0), (1970, 1, 1));
        assert_eq!(civil_from_days(-1), (1969, 12, 31));
        assert_eq!(civil_from_days(-719_528), (0, 1, 1));
        assert_eq!(civil_from_days(11_016), (2000, 2, 29));
    }

    #[test]
    fn the_clock_is_the_targets() {
        let wasm = cfg!(target_arch = "wasm32");
        assert_eq!(target_clock(-1), if wasm { -1000 } else { -1 });
        assert_eq!(target_clock(-1000), -1000);
        assert_eq!(
            target_clock(1_711_846_800_123),
            if wasm {
                1_711_846_800_000
            } else {
                1_711_846_800_123
            }
        );
    }
}
