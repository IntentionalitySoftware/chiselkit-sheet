//! Generates the write-time admission table from the workspace manifest
//! `tiers.toml`: the canonical name of every function a lower tier installs,
//! with that tier.

use std::env;
use std::fs;
use std::path::PathBuf;

const TIERS: [&str; 4] = ["tier0_calc", "tier1_table", "tier2_finance", "tier3_full"];

fn main() {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let manifest = root.join("../../tiers.toml");
    println!("cargo:rerun-if-changed={}", manifest.display());
    println!("cargo:rerun-if-changed=build.rs");
    let doc: toml::Table = fs::read_to_string(&manifest)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", manifest.display()))
        .parse()
        .unwrap_or_else(|e| panic!("invalid {}: {e}", manifest.display()));
    let mut table = String::from("&[\n");
    for (tier, feature) in TIERS.iter().enumerate() {
        let row = doc
            .get(*feature)
            .and_then(|v| v.as_table())
            .unwrap_or_else(|| panic!("tiers.toml: [{feature}] missing"));
        let functions = row
            .get("functions")
            .and_then(|v| v.as_array())
            .unwrap_or_else(|| panic!("tiers.toml: [{feature}] functions missing"));
        row.get("xlsx_io")
            .and_then(|v| v.as_bool())
            .unwrap_or_else(|| panic!("tiers.toml: [{feature}] xlsx_io missing"));
        for name in functions {
            let name = name.as_str().expect("function names are strings");
            if tier == 3 {
                assert_eq!(name, "*", "tier3_full installs every remaining function");
                continue;
            }
            assert!(
                name == name.to_uppercase() && !name.is_empty(),
                "tiers.toml: {name} is not a canonical uppercase name"
            );
            table.push_str(&format!("    ({name:?}, {tier}),\n"));
        }
    }
    table.push_str("]\n");
    let out = PathBuf::from(env::var("OUT_DIR").unwrap());
    fs::write(out.join("tier_table.rs"), table).unwrap();
}
