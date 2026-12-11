//! Trusted host inputs, parsed from the raw text of `host.json` on both hosts.
//!
//! The stdio CLI reads the file and the Worker receives it as a `text`
//! binding; either way serde_json decodes it, so a `u64` seed above 2^53
//! (up to 2^64-1) and every clock reach the engine with all of their bits.

use serde::Deserialize;

/// Trusted host inputs. A missing `load` or `edit` uses the real clock and
/// fresh entropy.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HostConfig {
    pub load: Option<HostInputs>,
    pub edit: Option<HostInputs>,
    #[serde(default)]
    pub audit: bool,
    #[serde(default)]
    pub m7_trace: bool,
}

/// One transaction's clock and seed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HostInputs {
    pub clock_ms: i64,
    pub seed: u64,
}

impl HostConfig {
    /// Parses the exact text of `host.json`, or refuses with the typed JSON
    /// error both hosts report.
    pub fn parse(text: &str) -> Result<Self, String> {
        serde_json::from_str(text).map_err(|e| {
            serde_json::json!({"code": "InvalidHost", "message": format!("invalid host configuration: {e}")})
                .to_string()
        })
    }
}

impl HostInputs {
    /// `configured`, or the live clock and a 63-bit seed from 8 bytes of entropy.
    pub fn or_live(configured: Option<HostInputs>, now_ms: i64, entropy: [u8; 8]) -> HostInputs {
        configured.unwrap_or(HostInputs {
            clock_ms: now_ms,
            seed: u64::from_le_bytes(entropy) >> 1,
        })
    }
}
