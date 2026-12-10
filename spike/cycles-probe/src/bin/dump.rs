fn main() {
    let name = std::env::args().nth(1).unwrap();
    for case in cycles_probe::corpus() {
        if case.name == name {
            for (s, r, c, f) in &case.cells {
                println!("{}!R{}C{} {}", case.sheets[*s as usize], r, c, f);
            }
        }
    }
}
