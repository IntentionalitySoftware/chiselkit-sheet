//! The only WASM surface of a generated facade. A host can construct a
//! facade from a bundle, restore it from its journal, list and call its
//! tools, and read the private journal and full-state commitment it persists.
//! No cell, edit, batch, patch or workbook access is exported.

use engine_core::RowDelta;
use engine_facade::{Facade as Runtime, FacadeError};
use wasm_bindgen::prelude::*;

fn refuse(error: FacadeError) -> JsValue {
    JsValue::from_str(&error.to_json())
}

fn clock(clock_ms: f64) -> Result<i64, JsValue> {
    if clock_ms.is_finite() && clock_ms.fract() == 0.0 && clock_ms.abs() <= 9_007_199_254_740_991.0
    {
        Ok(clock_ms as i64)
    } else {
        Err(JsValue::from_str(
            "{\"code\":\"InvalidHost\",\"message\":\"clock_ms must be an integer\"}",
        ))
    }
}

#[wasm_bindgen]
pub struct Facade {
    runtime: Runtime,
}

#[wasm_bindgen]
impl Facade {
    /// Loads the bundle's workbook as tx 1 with the host's load clock and seed.
    #[wasm_bindgen(constructor)]
    pub fn new(bundle: &str, clock_ms: f64, seed: u64) -> Result<Facade, JsValue> {
        let runtime = Runtime::load(bundle, clock(clock_ms)?, seed).map_err(refuse)?;
        Ok(Facade { runtime })
    }

    /// Replays a complete journal (a JSON array of RowDeltas, the load first).
    pub fn restore(bundle: &str, journal: &str) -> Result<Facade, JsValue> {
        let runtime = Runtime::restore_json(bundle, journal).map_err(refuse)?;
        Ok(Facade { runtime })
    }

    /// The MCP `tools/list` entries as JSON.
    pub fn tools(&self) -> String {
        self.runtime.tools().to_string()
    }

    /// A `CallToolResult` as JSON, or `{"unknownTool":true}`.
    pub fn call(
        &mut self,
        name: &str,
        arguments: &str,
        clock_ms: f64,
        seed: u64,
    ) -> Result<String, JsValue> {
        Ok(self
            .runtime
            .call_json(name, arguments, clock(clock_ms)?, seed))
    }

    /// The whole journal as a JSON array.
    pub fn journal(&self) -> String {
        serde_json::to_string(self.runtime.journal()).unwrap_or_default()
    }

    /// The journal entries after transaction `tx`, as a JSON array of
    /// compact RowDelta texts, one per committed transaction.
    #[wasm_bindgen(js_name = journalSince)]
    pub fn journal_since(&self, tx: u32) -> Vec<String> {
        let journal: &[RowDelta] = self.runtime.journal();
        journal
            .iter()
            .skip(tx as usize)
            .map(|delta| serde_json::to_string(delta).unwrap_or_default())
            .collect()
    }

    /// The M4 full-state SHA-256 commitment of the committed workbook.
    #[wasm_bindgen(js_name = stateDigest)]
    pub fn state_digest(&self) -> String {
        self.runtime.state_digest()
    }
}
