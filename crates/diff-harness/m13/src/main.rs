//! The M13 native host (docs/contracts/m13.md §2): the engine's `Sessions` behind a byte-exact pipe,
//! so tests/m13/gate.mjs compares native replies byte for byte, as it does the WASM ones.
//! Request frame: u32le JSON length, u32le file length, the bytes. Reply frame: u32le length, the bytes.
use engine_wasm::{Sessions, SESSION_ABI};
use std::io::{self, Read, Write};

fn main() {
    assert_eq!(SESSION_ABI, 1_u32);
    let mut sessions = Sessions::default();
    let (mut input, mut output) = (io::stdin().lock(), io::stdout().lock());
    let mut head = [0u8; 8];
    while input.read_exact(&mut head).is_ok() {
        let json = u32::from_le_bytes(head[..4].try_into().unwrap()) as usize;
        let file = u32::from_le_bytes(head[4..].try_into().unwrap()) as usize;
        let mut body = vec![0u8; json + file];
        input.read_exact(&mut body).unwrap();
        let reply = sessions.call(&body[..json], &body[json..]);
        output.write_all(&(reply.len() as u32).to_le_bytes()).unwrap();
        output.write_all(&reply).unwrap();
        output.flush().unwrap();
    }
}
