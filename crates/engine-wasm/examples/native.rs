fn main() {
    let path = std::env::args().nth(1).expect("request path");
    let input = std::fs::read_to_string(path).expect("read");
    print!("{}", engine_wasm::run_json(&input));
}
