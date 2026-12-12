use std::io::Read;

fn main() {
    let mut request = String::new();
    std::io::stdin().read_to_string(&mut request).unwrap();
    println!("{}", m9_pristine::evaluate(&request));
}
