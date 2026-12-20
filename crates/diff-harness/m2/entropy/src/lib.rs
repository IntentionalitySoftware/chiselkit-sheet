//! Deterministic host entropy for the pinned oracle's native `rand::random()` leaf.
use std::cell::Cell;

thread_local! {
    static STREAM: Cell<u64> = const { Cell::new(0) };
    static FROZEN: Cell<bool> = const { Cell::new(false) };
}

/// While frozen every draw is the same value and the stream does not move, so a result cannot
/// depend on where in the stream a draw falls (the M2 departure audit, docs/contracts/m13.md §4.1).
pub fn freeze(on: bool) {
    FROZEN.set(on);
}

pub fn reset(seed: u64) {
    STREAM.set(seed);
}

/// Where the stream is: `reset(state())` rewinds to it.
pub fn state() -> u64 {
    STREAM.get()
}

pub fn random() -> f64 {
    if FROZEN.get() {
        return 0.4375;
    }
    let mut x = STREAM.get().wrapping_add(0x9e3779b97f4a7c15);
    STREAM.set(x);
    x = (x ^ (x >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94d049bb133111eb);
    ((x ^ (x >> 31)) >> 11) as f64 / (1u64 << 53) as f64
}
