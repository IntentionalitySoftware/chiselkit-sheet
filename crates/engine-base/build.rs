// At build time, we grab the release version from the git tag.
// This is used by INFO("release")
use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;

fn run_git(args: &[&str]) -> Option<String> {
    let out = Command::new("git").args(args).output().ok()?;
    if !out.status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

fn main() {
    println!("cargo:rerun-if-changed=.git/HEAD");
    println!("cargo:rerun-if-changed=.git/refs");

    // Prefer exact tag
    let version = run_git(&["describe", "--tags", "--exact-match"])
        .or_else(|| run_git(&["describe", "--tags", "--dirty", "--always"]))
        .unwrap_or_else(|| "unknown".into());

    println!("cargo:rustc-env=GIT_VERSION={}", version);

    tier_tables();
}

// Generates the tier dispatch tables in `src/tiers.rs` from the workspace
// manifest `tiers.toml`: for each function a lower tier installs, the arm
// of the upstream dispatch `match` that runs it, under that tier's feature.


const TIERS: [&str; 4] = ["tier0_calc", "tier1_table", "tier2_finance", "tier3_full"];

fn normalize(name: &str) -> String {
    name.trim_start_matches("r#")
        .chars()
        .filter(|c| *c != '.' && *c != '_')
        .flat_map(char::to_uppercase)
        .collect()
}

fn tier_tables() {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let manifest = root.join("../../tiers.toml");
    let functions = root.join("src/functions/mod.rs");
    println!("cargo:rerun-if-changed={}", manifest.display());
    println!("cargo:rerun-if-changed={}", functions.display());
    println!("cargo:rerun-if-changed=build.rs");

    let doc: toml::Table = fs::read_to_string(&manifest)
        .unwrap_or_else(|e| panic!("cannot read {}: {e}", manifest.display()))
        .parse()
        .unwrap_or_else(|e| panic!("invalid {}: {e}", manifest.display()));
    let source = fs::read_to_string(&functions).unwrap();

    // `field => Variant` of the English lookup table: the field is the
    // function's English name without its dots.
    let lookup = source
        .split("impl_function_lookup! {")
        .nth(1)
        .expect("upstream function lookup table");
    let lookup = &lookup[..lookup.find("\n}").unwrap()];
    let mut variants: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for line in lookup.lines() {
        let line = line.trim().trim_end_matches(',');
        if let Some((field, variant)) = line.split_once("=>") {
            variants
                .entry(normalize(field.trim()))
                .or_default()
                .push(variant.trim().to_string());
        }
    }
    // `Function::Variant => expression,` of the upstream dispatch match.
    let dispatch = source
        .split("fn evaluate_function(")
        .nth(1)
        .and_then(|body| body.split_once("match kind {"))
        .map(|(_, arms)| arms)
        .expect("upstream dispatch match");
    let dispatch = &dispatch[..dispatch.find("\n        }\n").unwrap()];
    let mut arms: BTreeMap<String, String> = BTreeMap::new();
    for line in dispatch.lines() {
        let line = line.trim();
        if let Some(rest) = line.strip_prefix("Function::") {
            let (variant, expr) = rest.split_once(" => ").expect("one-line dispatch arm");
            arms.insert(variant.to_string(), expr.trim_end_matches(',').to_string());
        }
    }

    let mut code = String::new();
    let mut table = String::new();
    let mut seen = BTreeMap::new();
    for (tier, feature) in TIERS.iter().enumerate().take(3) {
        let row = doc
            .get(*feature)
            .and_then(|v| v.get("functions"))
            .and_then(|v| v.as_array())
            .unwrap_or_else(|| panic!("tiers.toml: [{feature}] functions missing"));
        for name in row {
            let name = name.as_str().expect("function names are strings");
            let candidates = variants
                .get(&normalize(name))
                .unwrap_or_else(|| panic!("tiers.toml: unknown function {name} in [{feature}]"));
            assert!(
                candidates.len() == 1,
                "tiers.toml: {name} names several upstream functions"
            );
            let variant = &candidates[0];
            assert!(
                seen.insert(variant.clone(), tier).is_none(),
                "tiers.toml: {name} is listed twice"
            );
            let arm = arms
                .get(variant)
                .unwrap_or_else(|| panic!("no dispatch arm for {variant}"));
            code.push_str(&format!(
                "            #[cfg(feature = \"{feature}\")]\n            Function::{variant} => {arm},\n"
            ));
            table.push_str(&format!("    (\"{name}\", Function::{variant}, {tier}),\n"));
        }
    }
    let out = PathBuf::from(env::var("OUT_DIR").unwrap());
    fs::write(
        out.join("tier_dispatch.rs"),
        format!("match kind {{\n{code}            _ => capability_not_installed(kind, cell),\n        }}\n"),
    )
    .unwrap();
    fs::write(
        out.join("tier_table.rs"),
        format!("&[\n{table}]\n"),
    )
    .unwrap();
}
