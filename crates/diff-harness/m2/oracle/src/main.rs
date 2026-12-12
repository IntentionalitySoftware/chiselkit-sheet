fn reset_entropy(_: u64) {}
fn entropy_state() -> u64 {
    0
}

include!("../../oracle-driver.rs");
