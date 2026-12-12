use engine_wasm::{Sessions, SESSION_ABI};
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};

#[path = "../../../../tests/m8/work.rs"]
mod work;

fn main() {
    assert_eq!(SESSION_ABI, 1_u32);
    if std::env::args().nth(1).as_deref() == Some("work") {
        return work::check();
    }
    let mut sessions = Sessions::default();
    let mut out = io::stdout().lock();
    for line in io::stdin().lock().lines() {
        let packet: Value = serde_json::from_str(&line.unwrap()).unwrap();
        let request = packet["request"].as_str().unwrap().as_bytes();
        let file: Vec<u8> = serde_json::from_value(packet["file"].clone()).unwrap();
        let bytes: Vec<u8> = sessions.call(request, &file);
        let response = if bytes.starts_with(b"PK\x03\x04") {
            json!({"file":bytes})
        } else {
            json!({"result":serde_json::from_slice::<Value>(&bytes).unwrap()})
        };
        writeln!(out, "{response}").unwrap();
        out.flush().unwrap();
    }
}
