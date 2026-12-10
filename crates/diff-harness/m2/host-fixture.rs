pub const FORMULAS: [&str; 3] = ["=NOW()", "=TODAY()", "=RAND()"];

pub fn ambient(lane: usize) -> (i64, u64) {
    [(946684799000, 27), (1893456001000, 831)][lane]
}

pub fn batch(lane: usize, step: usize) -> (i64, u64) {
    (
        [0, -86400001, 1700000000000][step] + lane as i64 * 86400000,
        [831, i64::MAX as u64, 27][step] - lane as u64,
    )
}
