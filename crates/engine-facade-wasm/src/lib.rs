//! The only WASM surface of a facade: construct, list tools, call a tool,
//! read the journal. No cell, batch or workbook access is exported.

#[cfg(target_arch = "wasm32")]
use wasm_bindgen::prelude::*;

use engine_facade::FacadeRuntime;

#[cfg_attr(target_arch = "wasm32", wasm_bindgen)]
pub struct Facade {
    runtime: FacadeRuntime,
}

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen]
impl Facade {
    #[wasm_bindgen(constructor)]
    pub fn new(
        book_ops_json: &str,
        facade_json: &str,
        clock_ms: f64,
        seed: f64,
    ) -> Result<Facade, JsValue> {
        FacadeRuntime::load(book_ops_json, facade_json, clock_ms as i64, seed as u64)
            .map(|runtime| Facade { runtime })
            .map_err(|e| JsValue::from_str(&e))
    }

    pub fn restore(
        book_ops_json: &str,
        facade_json: &str,
        journal_json: &str,
    ) -> Result<Facade, JsValue> {
        FacadeRuntime::restore(book_ops_json, facade_json, journal_json)
            .map(|runtime| Facade { runtime })
            .map_err(|e| JsValue::from_str(&e))
    }

    pub fn tools(&self) -> String {
        self.runtime.tools_json()
    }

    pub fn call(&mut self, name: &str, args_json: &str, clock_ms: f64, seed: f64) -> String {
        self.runtime
            .call_json(name, args_json, clock_ms as i64, seed as u64)
    }

    pub fn journal(&self) -> String {
        self.runtime.journal_json()
    }

    #[wasm_bindgen(js_name = journalSince)]
    pub fn journal_since(&self, n: usize) -> String {
        self.runtime.journal_since(n)
    }
}

#[cfg(not(target_arch = "wasm32"))]
impl Facade {
    pub fn new(
        book_ops_json: &str,
        facade_json: &str,
        clock_ms: f64,
        seed: f64,
    ) -> Result<Facade, String> {
        FacadeRuntime::load(book_ops_json, facade_json, clock_ms as i64, seed as u64)
            .map(|runtime| Facade { runtime })
    }
}
