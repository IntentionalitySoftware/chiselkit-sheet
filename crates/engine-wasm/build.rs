//! Checks the requested artifact against the workspace manifest `tiers.toml`
//! (only a tier whose table sets `xlsx_io` may link the XLSX adapter) and
//! links the WebAssembly stack that engine-core's bounded recursion needs.

use std::env;
use std::fs;
use std::path::PathBuf;

/// Bytes of WebAssembly stack (linear memory below the data segment).
const WASM_STACK: u64 = 16 << 20;

fn main() {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let manifest = root.join("../../tiers.toml");
    println!("cargo:rerun-if-changed={}", manifest.display());
    println!("cargo:rerun-if-changed=build.rs");
    let doc: toml::Table = fs::read_to_string(&manifest)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", manifest.display()))
        .parse()
        .unwrap_or_else(|e| panic!("invalid {}: {e}", manifest.display()));
    let tier = ["tier3_full", "tier2_finance", "tier1_table", "tier0_calc"]
        .into_iter()
        .find(|t| env::var_os(format!("CARGO_FEATURE_{}", t.to_uppercase())).is_some());
    if env::var_os("CARGO_FEATURE_XLSX_IO").is_some() {
        let allowed = tier
            .and_then(|t| doc.get(t))
            .and_then(|row| row.get("xlsx_io"))
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        assert!(allowed, "tiers.toml: {tier:?} does not install xlsx_io");
    }
    if env::var("CARGO_CFG_TARGET_ARCH").as_deref() == Ok("wasm32") {
        println!("cargo:rustc-link-arg-cdylib=-zstack-size={WASM_STACK}");
    }
}
