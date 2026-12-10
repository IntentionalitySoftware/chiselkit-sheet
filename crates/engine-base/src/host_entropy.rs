//! Host-seeded entropy for `RAND`, `RANDBETWEEN` and `RANDARRAY`.
//!
//! One SplitMix64 stream per thread replaces upstream's `rand::random()` /
//! `js_sys::Math::random()` leaf. The host resets it to the batch seed before
//! the first operation of a batch; every draw advances it, in the order the
//! evaluator calls the leaf.

use std::cell::Cell;

thread_local! {
    static STATE: Cell<u64> = const { Cell::new(0) };
}

/// Restarts the stream at `seed`.
pub fn reset(seed: u64) {
    STATE.with(|s| s.set(seed));
}

/// The current stream state, for restoring it later with `reset`.
pub fn state() -> u64 {
    STATE.with(|s| s.get())
}

/// Advances the stream and returns the high 53 bits of the output as a
/// binary64 number in `[0, 1)`.
pub fn draw() -> f64 {
    let s = STATE.with(|s| {
        let next = s.get().wrapping_add(0x9e37_79b9_7f4a_7c15);
        s.set(next);
        next
    });
    let mut z = (s ^ (s >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    ((z ^ (z >> 31)) >> 11) as f64 * (1.0 / (1u64 << 53) as f64)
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
}
