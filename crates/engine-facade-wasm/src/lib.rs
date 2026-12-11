//! The only WASM surface of a generated facade. A host can construct a
//! facade from a bundle, restore it from its journal, hand it the raw bytes of
//! one MCP message, and read the private journal and full-state commitment it
//! persists. No cell, edit, batch, patch or workbook access is exported, and
//! the host never decodes a client value: [`engine_facade_mcp::Endpoint`]
//! does, exactly as the stdio CLI does. The trusted host configuration also
//! arrives as the raw text of `host.json` and is parsed here, so no clock or
//! `u64` seed ever exists as a JavaScript number.

use engine_core::RowDelta;
use engine_facade::{Facade as Runtime, FacadeError};
use engine_facade_mcp::{Endpoint, HostConfig, HostInputs};
use wasm_bindgen::prelude::*;

fn refuse(error: FacadeError) -> JsValue {
    JsValue::from_str(&error.to_json())
}

fn invalid_host(message: &str) -> JsValue {
    JsValue::from_str(&serde_json::json!({"code": "InvalidHost", "message": message}).to_string())
}

fn host(text: Option<String>) -> Result<HostConfig, JsValue> {
    match text {
        Some(text) => HostConfig::parse(&text).map_err(|e| JsValue::from_str(&e)),
        None => Ok(HostConfig::default()),
    }
}

/// The configured inputs, or the live clock (`Date.now()`, always a safe
/// integer) and eight bytes of entropy.
fn inputs(
    configured: Option<HostInputs>,
    now_ms: f64,
    entropy: &[u8],
) -> Result<HostInputs, JsValue> {
    if configured.is_some() {
        return Ok(HostInputs::or_live(configured, 0, [0; 8]));
    }
    if !(now_ms.is_finite() && now_ms.fract() == 0.0 && now_ms.abs() <= 9_007_199_254_740_991.0) {
        return Err(invalid_host("the live clock must be a safe integer"));
    }
    let entropy: [u8; 8] = entropy
        .try_into()
        .map_err(|_| invalid_host("live entropy must be 8 bytes"))?;
    Ok(HostInputs::or_live(None, now_ms as i64, entropy))
}

#[wasm_bindgen]
pub struct Facade {
    endpoint: Endpoint,
    host: HostConfig,
}

#[wasm_bindgen]
impl Facade {
    /// Loads the bundle's workbook as tx 1 with `host`'s load clock and seed
    /// (the raw `host.json` text), or the live clock and entropy.
    #[wasm_bindgen(constructor)]
    pub fn new(
        bundle: &str,
        host_json: Option<String>,
        now_ms: f64,
        entropy: &[u8],
    ) -> Result<Facade, JsValue> {
        let host = host(host_json)?;
        let load = inputs(host.load, now_ms, entropy)?;
        let runtime = Runtime::load(bundle, load.clock_ms, load.seed).map_err(refuse)?;
        Ok(Facade {
            endpoint: Endpoint::new(runtime),
            host,
        })
    }

    /// Replays a complete journal (a JSON array of RowDeltas, the load first)
    /// with each transaction's recorded clock and seed; `host` applies only to
    /// new transactions.
    pub fn restore(
        bundle: &str,
        journal: &str,
        host_json: Option<String>,
    ) -> Result<Facade, JsValue> {
        let host = host(host_json)?;
        let runtime = Runtime::restore_json(bundle, journal).map_err(refuse)?;
        Ok(Facade {
            endpoint: Endpoint::new(runtime),
            host,
        })
    }

    /// The MCP `tools/list` entries as JSON.
    pub fn tools(&self) -> String {
        self.endpoint.facade().tools().to_string()
    }

    /// The response to one JSON-RPC message (its raw UTF-8 bytes), or the
    /// empty string when it has none (a notification).
    /// New transactions use `host`'s edit clock and seed, or the live clock
    /// and entropy.
    pub fn call(&mut self, message: &[u8], now_ms: f64, entropy: &[u8]) -> Result<String, JsValue> {
        let edit = inputs(self.host.edit, now_ms, entropy)?;
        Ok(self
            .endpoint
            .handle(message, edit.clock_ms, edit.seed)
            .unwrap_or_default())
    }

    /// The whole journal as a JSON array.
    pub fn journal(&self) -> String {
        serde_json::to_string(self.endpoint.facade().journal()).unwrap_or_default()
    }

    /// The journal entries after transaction `tx`, as a JSON array of
    /// compact RowDelta texts, one per committed transaction.
    #[wasm_bindgen(js_name = journalSince)]
    pub fn journal_since(&self, tx: u32) -> Vec<String> {
        let journal: &[RowDelta] = self.endpoint.facade().journal();
        journal
            .iter()
            .skip(tx as usize)
            .map(|delta| serde_json::to_string(delta).unwrap_or_default())
            .collect()
    }

    /// The M4 full-state SHA-256 commitment of the committed workbook, or
    /// the empty string when the host did not ask for an audit.
    #[wasm_bindgen(js_name = stateDigest)]
    pub fn state_digest(&self) -> String {
        if self.host.audit {
            self.endpoint.facade().state_digest()
        } else {
            String::new()
        }
    }
}
