use engine_core::RowDelta;
use engine_store::SqliteStore;
use std::{
    env,
    io::{self, BufRead},
    path::Path,
};

fn main() {
    let args: Vec<_> = env::args().collect();
    let mut store = SqliteStore::open(Path::new(&args[2])).unwrap();
    match args[1].as_str() {
        "write" => {
            for line in io::stdin().lock().lines() {
                let delta: RowDelta = serde_json::from_str(&line.unwrap()).unwrap();
                store.append(&delta).unwrap();
            }
        }
        "read" => println!("{}", serde_json::to_string(&store.load().unwrap()).unwrap()),
        _ => panic!("expected read or write"),
    }
}
