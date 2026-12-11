use std::process::Command;

#[test]
fn embedded_wasm_tz_release_matches_pinned_oracle() {
    let node = Command::new("node")
        .args([
            "-p",
            "JSON.stringify([process.versions.node, process.versions.tz])",
        ])
        .output()
        .unwrap();
    assert!(node.status.success());
    let [version, tz]: [String; 2] = serde_json::from_slice(&node.stdout).unwrap();
    assert_eq!(version, "24.22.3", "use the oracle's pinned Node");
    assert!(!tz.is_empty());
    assert_eq!(engine_tz::WASM_IANA_TZDB_VERSION, tz, "embedded vs oracle");
}
