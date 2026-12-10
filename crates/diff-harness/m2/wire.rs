use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::io::{self, BufRead};
use std::sync::atomic::{AtomicUsize, Ordering};

static SINES: AtomicUsize = AtomicUsize::new(0);

extern "C" {
    fn __real_sin(x: f64) -> f64;
}

#[no_mangle]
extern "C" fn __wrap_sin(x: f64) -> f64 {
    SINES.fetch_add(1, Ordering::Relaxed);
    unsafe { __real_sin(x) }
}

pub fn take_sines() -> usize {
    SINES.swap(0, Ordering::Relaxed)
}

pub type Addr = (u32, i32, i32);

#[derive(Deserialize)]
pub struct Request {
    pub clock_ms: i64,
    pub seed: u64,
    pub ops: Value,
    #[serde(default)]
    pub reject: bool,
}

pub fn stream() -> (Vec<Addr>, impl Iterator<Item = Value>) {
    let mut lines = io::stdin().lock().lines();
    let cells = serde_json::from_str(&lines.next().unwrap().unwrap()).unwrap();
    (
        cells,
        lines.map(|line| serde_json::from_str(&line.unwrap()).unwrap()),
    )
}

pub fn snapshot(
    sheets: Vec<(u32, String)>,
    addresses: impl IntoIterator<Item = Addr>,
    mut read: impl FnMut(Addr, u32) -> (Option<String>, Value),
) -> Value {
    let mut cells = Vec::new();
    for p in addresses.into_iter().collect::<BTreeSet<_>>() {
        let Some(index) = sheets.iter().position(|s| s.0 == p.0) else {
            continue;
        };
        let (input, value) = read(p, index as u32);
        if input.is_some() || value != json!(["blank"]) {
            cells.push(json!([p.0, p.1, p.2, input, value]));
        }
    }
    json!({"sheets": sheets, "cells": cells})
}
