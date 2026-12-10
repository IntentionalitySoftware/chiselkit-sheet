//! Native only: the corpus on the upstream model, with default limits or,
//! with `unbounded` as argument, with no recursion limit on a 2 GiB stack,
//! with `tiny`, unwinding at every formula.
fn main() {
    let mode = std::env::args().nth(1).unwrap_or_default();
    let handle = std::thread::Builder::new()
        .stack_size(2 << 30)
        .spawn(move || {
            let limits = match mode.as_str() {
                "unbounded" => Some((usize::MAX, usize::MAX)),
                "tiny" => Some((1, 1)),
                _ => None,
            };
            for case in cycles_probe::corpus() {
                match cycles_probe::run_case_model(&case, limits) {
                    Ok(line) => println!("{line}"),
                    Err(e) => println!("{} ERROR {e}", case.name),
                }
            }
        })
        .unwrap();
    handle.join().unwrap();
}
