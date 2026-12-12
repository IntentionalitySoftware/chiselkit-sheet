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
use engine_facade_mcp::{CallHost, Endpoint, HostConfig, HostInputs};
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
extern "C" {
    #[wasm_bindgen(typescript_type = "{ enabled: boolean }")]
    pub type TraceConfig;
    #[wasm_bindgen(method, setter)]
    fn set_enabled(this: &TraceConfig, enabled: bool);

    #[wasm_bindgen(
        typescript_type = "{ lookup(id: number): string | undefined; applied(id: number, result: string): void; readonly clock: number; readonly entropy: Uint8Array }"
    )]
    pub type Host;
    #[wasm_bindgen(method, catch)]
    fn lookup(this: &Host, id: f64) -> Result<Option<String>, JsValue>;
    #[wasm_bindgen(method)]
    fn applied(this: &Host, id: f64, result: &str);
    #[wasm_bindgen(method, getter, catch)]
    fn clock(this: &Host) -> Result<f64, JsValue>;
    #[wasm_bindgen(method, getter, catch)]
    fn entropy(this: &Host) -> Result<Vec<u8>, JsValue>;
}

struct EditHost<'a> {
    io: &'a Host,
    edit: Option<HostInputs>,
}

impl CallHost for EditHost<'_> {
    type Error = JsValue;

    fn lookup(&self, id: u64) -> Result<Option<String>, JsValue> {
        self.io.lookup(id as f64)
    }

    fn applied(&self, id: u64, result: &str) {
        self.io.applied(id as f64, result);
    }

    fn edit_inputs(&self) -> Result<(i64, u64), JsValue> {
        let edit = match self.edit {
            Some(configured) => configured,
            None => inputs(None, self.io.clock()?, &self.io.entropy()?)?,
        };
        Ok((edit.clock_ms, edit.seed))
    }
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
        tracing: &TraceConfig,
    ) -> Result<Facade, JsValue> {
        let host = host(host_json)?;
        tracing.set_enabled(host.m7_trace);
        let load = inputs(host.load, now_ms, entropy)?;
        let runtime = Runtime::load(bundle, load.clock_ms, load.seed).map_err(refuse)?;
        Ok(Facade {
            endpoint: Endpoint::new(runtime),
            host,
        })
    }

    /// Replays a complete journal (a JSON array of RowDeltas, the load first)
    /// with each transaction's recorded clock and seed; `host` applies only to
    /// new transactions. With `rebase`, the journal's load may be another
    /// bundle's: this bundle's load replaces it and every committed edit is
    /// re-applied (`MigrationFailed` if one cannot be).
    pub fn restore(
        bundle: &str,
        journal: &str,
        host_json: Option<String>,
        tracing: &TraceConfig,
        rebase: bool,
    ) -> Result<Facade, JsValue> {
        let host = host(host_json)?;
        tracing.set_enabled(host.m7_trace);
        let journal: Vec<RowDelta> = serde_json::from_str(journal).map_err(|e| {
            refuse(FacadeError {
                code: "InvalidJournal",
                message: e.to_string(),
            })
        })?;
        let runtime = if rebase {
            Runtime::restore_rebased(bundle, &journal)
        } else {
            Runtime::restore(bundle, &journal)
        }
        .map_err(refuse)?;
        Ok(Facade {
            endpoint: Endpoint::new(runtime),
            host,
        })
    }

    /// Resumes from the checkpoint `checkpoint` (with value digest `digest`)
    /// on the journal's `load` row, then replays `rest` (a JSON array of the
    /// journal rows after the checkpoint). `SnapshotMismatch` if the
    /// checkpoint does not reproduce its digest.
    #[allow(clippy::too_many_arguments)]
    pub fn resume(
        bundle: &str,
        load: &str,
        checkpoint: &str,
        digest: &str,
        rest: &str,
        host_json: Option<String>,
        tracing: &TraceConfig,
        rebase: bool,
    ) -> Result<Facade, JsValue> {
        let host = host(host_json)?;
        tracing.set_enabled(host.m7_trace);
        let journal = |e: serde_json::Error| {
            refuse(FacadeError {
                code: "InvalidJournal",
                message: e.to_string(),
            })
        };
        let load: RowDelta = serde_json::from_str(load).map_err(journal)?;
        let rest: Vec<RowDelta> = serde_json::from_str(rest).map_err(journal)?;
        let runtime =
            Runtime::resume(bundle, &load, checkpoint, digest, &rest, rebase).map_err(refuse)?;
        Ok(Facade {
            endpoint: Endpoint::new(runtime),
            host,
        })
    }

    /// This engine's release id (`chiselkit-sheet-<version>`).
    pub fn release() -> String {
        engine_core::RELEASE.to_string()
    }

    /// The SHA-256 of a bundle's text.
    #[wasm_bindgen(js_name = bundleDigest)]
    pub fn bundle_digest(bundle: &str) -> String {
        engine_facade::bundle_digest(bundle)
    }

    /// Whether `host.json` accepts migrations of `kind` (`engine` or `bundle`).
    pub fn migrates(host_json: Option<String>, kind: &str) -> Result<bool, JsValue> {
        let host = host(host_json)?;
        Ok(match kind {
            "engine" => host.migrate.engine,
            "bundle" => host.migrate.bundle,
            _ => false,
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
    pub fn call(&mut self, message: &[u8], io: &Host) -> Result<String, JsValue> {
        let host = EditHost {
            io,
            edit: self.host.edit,
        };
        Ok(self.endpoint.handle(message, &host)?.unwrap_or_default())
    }

    /// The whole journal as a JSON array.
    pub fn journal(&self) -> String {
        serde_json::to_string(self.endpoint.facade().journal()).unwrap_or_default()
    }

    /// The journal entries after transaction `tx`, as a JSON array of
    /// compact RowDelta texts, one per committed transaction.
    #[wasm_bindgen(js_name = journalSince)]
    pub fn journal_since(&self, tx: u32) -> Vec<String> {
        let journal: &[RowDelta] = self.endpoint.facade().journal_since(tx as u64);
        journal
            .iter()
            .map(|delta| serde_json::to_string(delta).unwrap_or_default())
            .collect()
    }

    /// The last committed transaction ID.
    pub fn tx(&self) -> u32 {
        self.endpoint.facade().tx() as u32
    }

    /// The SHA-256 value digest of the committed workbook (the M4 full-state
    /// commitment), whether or not the host audits.
    #[wasm_bindgen(js_name = valueDigest)]
    pub fn value_digest(&self) -> String {
        self.endpoint.facade().state_digest()
    }

    /// The checkpoint of the committed head, for [`Facade::resume`].
    pub fn checkpoint(&self) -> String {
        self.endpoint.facade().checkpoint()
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
