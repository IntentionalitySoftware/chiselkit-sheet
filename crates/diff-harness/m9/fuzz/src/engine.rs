//! The engine under test behind a trait, so the oracle-side controls can swap in mocks.

use engine_wasm::Sessions;
use serde_json::{json, Value};

/// Context cells (mixed values) far from A1 so that spills from A1 stay free.
pub const CONTEXT: [(&str, &str); 6] = [
    ("DA1", "1"),
    ("DA2", "abc"),
    ("DA3", "TRUE"),
    ("DA4", "=1/0"),
    ("DA5", "-1E16"),
    ("DA6", "0.5"),
];
/// Formula cell, then two reads: the A:CV block trimmed at its last row and row 1
/// trimmed at its last column. A spill too large for one read falls back to its
/// first 10,000 cells in that direction.
pub const READS: [(&str, &str); 2] = [("A:CV", "A1:CV100"), ("1:1", "A1:NTP1")];
pub const LIMIT: u32 = 10_000;
pub const CASES_PER_BOOK: u32 = 256;

/// The session shape above, for drivers that replay the cases on another host.
pub fn session_json() -> Value {
    json!({"context": CONTEXT, "reads": READS, "limit": LIMIT, "cases_per_book": CASES_PER_BOOK})
}

pub trait Engine {
    /// Evaluate the formula in A1 and return every session response: the apply
    /// first, then the reads of A1 and its possible spill area.
    fn eval(&mut self, formula: &str) -> Vec<Value>;
    /// Drop all state, e.g. after a panic.
    fn reset(&mut self);
}

/// The production session API (M8 ABI 1) on the current fork.
#[derive(Default)]
pub struct Production {
    sessions: Sessions,
    handle: Option<String>,
    uses: u32,
}

impl Production {
    fn call(&mut self, request: Value) -> Value {
        let bytes = self.sessions.call(request.to_string().as_bytes(), &[]);
        serde_json::from_slice(&bytes).expect("session response is JSON")
    }

    fn book(&mut self) -> String {
        if self.uses >= CASES_PER_BOOK {
            if let Some(handle) = self.handle.take() {
                let closed = self.call(json!({"op":"close","handle":handle}));
                assert!(closed.get("ok").is_some(), "close: {closed}");
            }
        }
        if self.handle.is_none() {
            let created = self.call(json!({"op":"create","clock_ms":"0","seed":"1"}));
            let handle = created["ok"]["handle"]
                .as_str()
                .expect("create")
                .to_string();
            let edits: Vec<_> = CONTEXT
                .iter()
                .map(|(r, input)| json!({"ref":r,"input":input}))
                .collect();
            let applied = self.call(
                json!({"op":"apply","handle":handle,"clock_ms":"0","seed":"1","edits":edits}),
            );
            assert!(applied.get("ok").is_some(), "context: {applied}");
            self.handle = Some(handle);
            self.uses = 0;
        }
        self.uses += 1;
        self.handle.clone().unwrap()
    }
}

impl Engine for Production {
    fn eval(&mut self, formula: &str) -> Vec<Value> {
        let handle = self.book();
        let applied = self.call(
            json!({"op":"apply","handle":handle,"clock_ms":"0","seed":"1",
            "edits":[{"ref":"A1","input":formula}]}),
        );
        if applied.get("ok").is_none() {
            return vec![applied];
        }
        let mut out = vec![applied];
        for (whole, bounded) in READS {
            let mut read = self.call(
                json!({"op":"read","handle":handle,"ref":whole,"limit":LIMIT,"formulas":false}),
            );
            if read["error"] == "ReadLimitExceeded" {
                read = self.call(json!({"op":"read","handle":handle,"ref":bounded,"limit":LIMIT,"formulas":false}));
            }
            out.push(read);
        }
        out
    }

    fn reset(&mut self) {
        *self = Production::default();
    }
}
