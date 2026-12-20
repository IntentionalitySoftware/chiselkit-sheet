fn reset_entropy(_: u64) {}
fn entropy_state() -> u64 {
    0
}
fn freeze_entropy(_: bool) {}

include!("../../oracle-driver.rs");
