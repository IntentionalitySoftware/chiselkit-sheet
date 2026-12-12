#[path = "work-probe.rs"]
mod probe;

pub fn check() {
    probe::check(std::path::Path::new("tests/m8/fixtures"), |bytes| {
        let mut sessions = engine_wasm::Sessions::default();
        let result = sessions.call(br#"{"op":"open","clock_ms":"0","seed":"0"}"#, bytes);
        let response: serde_json::Value = serde_json::from_slice(&result).unwrap();
        assert!(response["ok"]["handle"].is_string(), "{response}");
        let read = serde_json::json!({
            "op":"read", "handle":response["ok"]["handle"],
            "ref":"C1:C300", "limit":300, "formulas":false
        });
        let output = sessions.call(read.to_string().as_bytes(), &[]);
        let result: serde_json::Value = serde_json::from_slice(&output).unwrap();
        assert_eq!(result["ok"]["rows"], 300);
        let edit = serde_json::json!({
            "op":"apply", "handle":response["ok"]["handle"], "clock_ms":"1", "seed":"2",
            "edits":[{"ref":"B300","input":"42"}]
        });
        let output = sessions.call(edit.to_string().as_bytes(), &[]);
        let result: serde_json::Value = serde_json::from_slice(&output).unwrap();
        let dependent = &result["ok"]["diff"]["recomputed_dependents"][0];
        assert_eq!(dependent["row"], 300);
        assert_eq!(dependent["col"], 3);
        assert_eq!(
            dependent["after"],
            serde_json::json!(["number", "4045000000000000"])
        );
    });
}
