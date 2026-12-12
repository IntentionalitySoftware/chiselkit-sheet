//! Host-seeded entropy for `RAND`, `RANDBETWEEN` and `RANDARRAY`.
//!
//! Two modes, chosen by the host:
//!
//! * The sequential stream: one SplitMix64 stream per thread replaces
//!   upstream's `rand::random()` / `js_sys::Math::random()` leaf. The host
//!   resets it to the batch seed; every draw advances it, in the order the
//!   evaluator calls the leaf.
//! * Keyed draws, while the host has installed a key: each formula cell
//!   draws from its own SplitMix64 stream, keyed by the seed, the transaction
//!   number, the cell's stable sheet ID, its row and its column. The `k`-th
//!   draw of a cell is a pure function of that key and `k`, so neither the
//!   order in which cells are evaluated nor unrelated formulas move it. The
//!   evaluator calls `begin_run` each time it starts running a formula, so a
//!   formula replayed after an unwind or a restart draws from 1 again.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;

use crate::expressions::types::CellReferenceIndex;

const GAMMA: u64 = 0x9e37_79b9_7f4a_7c15;

thread_local! {
    static STATE: Cell<u64> = const { Cell::new(0) };
    static KEYED: RefCell<Option<Keyed>> = const { RefCell::new(None) };
}

struct Keyed {
    seed: u64,
    tx: u64,
    /// Stable sheet ID by tab index.
    ids: Vec<u32>,
    /// Draws made so far by each cell, and its folded key.
    cells: HashMap<(u32, i32, i32), (u64, u64)>,
    draws: u64,
}

fn mix(mut z: u64) -> u64 {
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}

fn unit(z: u64) -> f64 {
    (z >> 11) as f64 * (1.0 / (1u64 << 53) as f64)
}

/// Restarts the sequential stream at `seed`.
pub fn reset(seed: u64) {
    STATE.with(|s| s.set(seed));
}

/// The current sequential stream state, for restoring it later with `reset`.
pub fn state() -> u64 {
    STATE.with(|s| s.get())
}

/// Advances the sequential stream and returns the high 53 bits of the output
/// as a binary64 number in `[0, 1)`.
pub fn draw() -> f64 {
    let s = STATE.with(|s| {
        let next = s.get().wrapping_add(GAMMA);
        s.set(next);
        next
    });
    unit(mix(s))
}

/// Installs keyed draws for transaction `tx` with `seed`; `ids` maps tab
/// indexes to stable sheet IDs. Replaces any key installed before.
pub fn install_key(seed: u64, tx: u64, ids: &[u32]) {
    KEYED.with(|k| {
        *k.borrow_mut() = Some(Keyed {
            seed,
            tx,
            ids: ids.to_vec(),
            cells: HashMap::new(),
            draws: 0,
        })
    });
}

/// Removes the installed key: draws use the sequential stream again.
pub fn remove_key() {
    KEYED.with(|k| *k.borrow_mut() = None);
}

/// A fresh run of the formula in `cell` starts: its next keyed draw is its
/// first again, whatever an earlier, abandoned run of it drew.
pub fn begin_run(cell: CellReferenceIndex) {
    KEYED.with(|k| {
        if let Some(keyed) = k.borrow_mut().as_mut() {
            if !keyed.cells.is_empty() {
                let sheet_id = keyed.sheet_id(cell.sheet);
                keyed.cells.remove(&(sheet_id, cell.row, cell.column));
            }
        }
    })
}

impl Keyed {
    fn sheet_id(&self, tab: u32) -> u32 {
        self.ids.get(tab as usize).copied().unwrap_or(tab)
    }
}

/// Starts every cell's draw ordinal again at 1, for a fresh evaluation.
/// Returns how many keyed draws were made since the last restart.
pub fn restart_draws() -> u64 {
    KEYED.with(|k| match k.borrow_mut().as_mut() {
        Some(keyed) => {
            keyed.cells.clear();
            std::mem::take(&mut keyed.draws)
        }
        None => 0,
    })
}

/// The `k`-th draw (from 1) of the cell `(sheet_id, row, col)` in
/// transaction `tx` with `seed`.
pub fn keyed_draw(seed: u64, tx: u64, (sheet_id, row, col): (u32, i32, i32), k: u64) -> f64 {
    unit(mix(fold(seed, tx, (sheet_id, row, col)).wrapping_add(k.wrapping_mul(GAMMA))))
}

fn fold(seed: u64, tx: u64, (sheet_id, row, col): (u32, i32, i32)) -> u64 {
    [tx, sheet_id as u64, row as u64, col as u64]
        .into_iter()
        .fold(seed, |s, field| mix(s.wrapping_add(GAMMA).wrapping_add(field)))
}

/// The next draw of `cell`: keyed when the host installed a key, otherwise
/// from the sequential stream.
pub fn draw_for(cell: CellReferenceIndex) -> f64 {
    let keyed = KEYED.with(|k| {
        let mut k = k.borrow_mut();
        let keyed = k.as_mut()?;
        let sheet_id = keyed.sheet_id(cell.sheet);
        let (seed, tx) = (keyed.seed, keyed.tx);
        let entry = keyed
            .cells
            .entry((sheet_id, cell.row, cell.column))
            .or_insert_with(|| (fold(seed, tx, (sheet_id, cell.row, cell.column)), 0));
        entry.1 += 1;
        keyed.draws += 1;
        Some(unit(mix(entry.0.wrapping_add(entry.1.wrapping_mul(GAMMA)))))
    });
    keyed.unwrap_or_else(draw)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seed_zero_reference_bits() {
        reset(0);
        assert_eq!(draw().to_bits(), 0x3fec_4415_072f_63b9);
        assert_eq!(draw().to_bits(), 0x3fdb_9e27_9aa8_6e58);
        reset(0);
        assert_eq!(draw().to_bits(), 0x3fec_4415_072f_63b9);
    }

    #[test]
    fn keyed_reference_bits() {
        assert_eq!(mix(GAMMA), 0xE220_A839_7B1D_CDAF);
        assert_eq!(keyed_draw(0, 1, (1, 1, 1), 1).to_bits(), 0x3fc7_acbc_bcb2_fa8c);
        assert_eq!(keyed_draw(0, 1, (1, 1, 1), 2).to_bits(), 0x3fe9_b782_7562_dca0);
        assert_eq!(
            keyed_draw(0x6FED_CBA9_8765_4321, 2, (3_700_400_123, 1, 2), 1).to_bits(),
            0x3fd6_2dca_5115_433e
        );
    }

    #[test]
    fn keyed_draws_follow_the_cell_not_the_order() {
        let cell = |sheet, row, column| CellReferenceIndex { sheet, row, column };
        install_key(9, 4, &[1, 77]);
        let a = draw_for(cell(1, 3, 2));
        let b = draw_for(cell(0, 1, 1));
        let a2 = draw_for(cell(1, 3, 2));
        assert_eq!(restart_draws(), 3);
        assert_eq!(draw_for(cell(1, 3, 2)).to_bits(), a.to_bits());
        assert_eq!(a.to_bits(), keyed_draw(9, 4, (77, 3, 2), 1).to_bits());
        assert_eq!(a2.to_bits(), keyed_draw(9, 4, (77, 3, 2), 2).to_bits());
        assert_eq!(b.to_bits(), keyed_draw(9, 4, (1, 1, 1), 1).to_bits());
        remove_key();
        reset(0);
        assert_eq!(draw_for(cell(0, 1, 1)).to_bits(), 0x3fec_4415_072f_63b9);
    }

    #[test]
    fn a_fresh_run_draws_from_the_first_ordinal() {
        let cell = |sheet, row, column| CellReferenceIndex { sheet, row, column };
        install_key(29, 1, &[1]);
        let first = draw_for(cell(0, 1, 2));
        draw_for(cell(0, 1, 2));
        draw_for(cell(0, 2, 2));
        begin_run(cell(0, 1, 2));
        assert_eq!(draw_for(cell(0, 1, 2)).to_bits(), first.to_bits());
        assert_eq!(draw_for(cell(0, 2, 2)).to_bits(), keyed_draw(29, 1, (1, 2, 2), 2).to_bits());
        remove_key();
    }
}
