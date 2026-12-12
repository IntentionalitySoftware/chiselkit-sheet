use std::io::{self, BufRead, Write};

fn main() {
    let bpe = tiktoken_rs::o200k_base().unwrap();
    let mut out = io::BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        let text: String = serde_json::from_str(&line.unwrap()).unwrap();
        writeln!(out, "{}", bpe.encode_ordinary(&text).len()).unwrap();
        out.flush().unwrap();
    }
}
