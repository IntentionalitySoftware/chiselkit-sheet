use engine_facade::FacadeRuntime;
use serde_json::{json, Value};

const BOOK: &str = include_str!("../../../facade/demo/dcf/book.json");
const FACADE: &str = include_str!("../../../facade/demo/dcf/app.facade.json");
const CLOCK: i64 = 1_765_000_000_000;

fn runtime() -> FacadeRuntime {
    FacadeRuntime::load(BOOK, FACADE, CLOCK, 7).unwrap()
}

#[test]
fn lists_only_domain_tools() {
    let rt = runtime();
    let names: Vec<String> = rt
        .tools()
        .iter()
        .map(|t| t["name"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(
        names,
        [
            "set_growth_assumptions",
            "set_margin_assumptions",
            "set_discount_rate",
            "get_valuation",
            "explain_valuation"
        ]
    );
    if std::env::var("SHOW").is_ok() {
        println!("{}", serde_json::to_string_pretty(&rt.tools()).unwrap());
    }
}

#[test]
fn raw_cell_tools_are_unknown() {
    let mut rt = runtime();
    for raw in [
        "set_cell",
        "apply_batch",
        "get_cell",
        "set_user_input",
        "evaluate",
    ] {
        let out = rt.call(
            raw,
            &json!({"sheet_id": 2, "row": 12, "col": 3, "input": "=1/0"}),
            CLOCK,
            1,
        );
        assert_eq!(out["error"]["code"], "unknown_tool", "{raw}");
    }
    assert!(rt.journal_json() == "[]");
}

#[test]
fn update_returns_only_moved_kpis() {
    let mut rt = runtime();
    let before = rt.call("get_valuation", &json!({}), CLOCK, 1);
    assert_eq!(before["ok"], true);
    let out = rt.call("set_discount_rate", &json!({"wacc_percent": 10}), CLOCK, 2);
    assert_eq!(out["ok"], true, "{out}");
    let moved = out["structured"]["moved"].as_object().unwrap();
    assert!(moved.contains_key("value_per_share"));
    assert!(
        !moved.contains_key("fcf"),
        "FCF does not depend on WACC: {out}"
    );
    let after = rt.call("get_valuation", &json!({}), CLOCK, 3);
    assert_eq!(after["structured"]["inputs"]["wacc"]["value"], json!(0.1));
    if std::env::var("SHOW").is_ok() {
        println!(
            "{}\n{}\n{}",
            serde_json::to_string_pretty(&before).unwrap(),
            serde_json::to_string_pretty(&out).unwrap(),
            serde_json::to_string_pretty(&after).unwrap()
        );
    }
}

#[test]
fn growth_path_and_margin_updates() {
    let mut rt = runtime();
    let out = rt.call(
        "set_growth_assumptions",
        &json!({"revenue_growth": [0.15, 0.12, 0.1, 0.08, 0.06]}),
        CLOCK,
        2,
    );
    assert_eq!(out["ok"], true, "{out}");
    assert!(out["structured"]["moved"]
        .as_object()
        .unwrap()
        .contains_key("fcf"));
    let out = rt.call(
        "set_margin_assumptions",
        &json!({"tax_rate": 0.21}),
        CLOCK,
        3,
    );
    assert_eq!(out["ok"], true, "{out}");
    assert_eq!(out["structured"]["tx_id"], 3);
}

#[test]
fn validation_rejects_without_mutating() {
    let mut rt = runtime();
    let cases = [
        ("set_discount_rate", json!({"wacc_percent": 45})),
        ("set_discount_rate", json!({"wacc_percent": "9"})),
        ("set_discount_rate", json!({})),
        (
            "set_discount_rate",
            json!({"wacc_percent": 9, "sheet": "Assumptions"}),
        ),
        (
            "set_growth_assumptions",
            json!({"revenue_growth": [0.1, 0.1]}),
        ),
        (
            "set_growth_assumptions",
            json!({"revenue_growth": ["=1/0", 0.1, 0.1, 0.1, 0.1]}),
        ),
        ("set_growth_assumptions", json!({"terminal_growth": 0.09})),
        ("set_growth_assumptions", json!({})),
        ("explain_valuation", json!({"kpi": "Assumptions!C12"})),
    ];
    for (tool, args) in cases {
        let out = rt.call(tool, &args, CLOCK, 1);
        assert_eq!(out["ok"], false, "{tool} {args} -> {out}");
    }
    // terminal growth 4.5% with WACC 9% passes the input range but violates the constraint margin
    let out = rt.call(
        "set_growth_assumptions",
        &json!({"terminal_growth": 0.085}),
        CLOCK,
        1,
    );
    assert_eq!(out["ok"], false);
    let out = rt.call("set_discount_rate", &json!({"wacc_percent": 3}), CLOCK, 1);
    assert_eq!(out["error"]["code"], "constraint_violation", "{out}");
    assert_eq!(rt.journal_json(), "[]");
}

#[test]
fn explain_names_drivers_and_constants() {
    let rt0 = runtime();
    let mut rt = rt0;
    let out = rt.call(
        "explain_valuation",
        &json!({"kpi": "value_per_share"}),
        CLOCK,
        1,
    );
    assert_eq!(out["ok"], true, "{out}");
    let s = &out["structured"];
    let drivers: Vec<&str> = s["drivers"]
        .as_array()
        .unwrap()
        .iter()
        .map(|d| d["input"].as_str().unwrap())
        .collect();
    assert_eq!(
        drivers,
        [
            "ebit_margin",
            "revenue_growth",
            "tax_rate",
            "terminal_growth",
            "wacc"
        ]
    );
    let consts: Vec<&str> = s["constants"]
        .as_array()
        .unwrap()
        .iter()
        .map(|d| d["label"].as_str().unwrap_or("?"))
        .collect();
    assert!(
        consts.contains(&"Net debt") && consts.contains(&"Diluted shares (m)"),
        "{consts:?}"
    );
    if std::env::var("SHOW").is_ok() {
        println!("{}", serde_json::to_string_pretty(&out).unwrap());
    }
}

#[test]
fn journal_restores_state() {
    let mut rt = runtime();
    rt.call(
        "set_discount_rate",
        &json!({"wacc_percent": 8.5}),
        CLOCK + 1,
        2,
    );
    rt.call(
        "set_growth_assumptions",
        &json!({"terminal_growth": 0.03}),
        CLOCK + 2,
        3,
    );
    let journal = rt.journal_json();
    let a = rt.call("get_valuation", &json!({}), CLOCK, 9);
    let mut back = FacadeRuntime::restore(BOOK, FACADE, &journal).unwrap();
    let b = back.call("get_valuation", &json!({}), CLOCK, 9);
    assert_eq!(a, b);
    let v: Value = serde_json::from_str(&journal).unwrap();
    assert_eq!(v.as_array().unwrap().len(), 2);
}

#[test]
fn spec_errors_are_caught_at_compile_time() {
    let mut bad: Value = serde_json::from_str(FACADE).unwrap();
    bad["inputs"]["wacc"]["ref"] = json!("Valuation!C7");
    let e = FacadeRuntime::load(BOOK, &bad.to_string(), CLOCK, 7)
        .err()
        .unwrap();
    assert!(e.contains("formula"), "{e}");
    let mut bad: Value = serde_json::from_str(FACADE).unwrap();
    bad["tools"].as_array_mut().unwrap().truncate(2);
    assert!(FacadeRuntime::load(BOOK, &bad.to_string(), CLOCK, 7).is_err());
    let mut bad: Value = serde_json::from_str(FACADE).unwrap();
    bad["pin"] = json!("fnv64:0000000000000000");
    assert!(FacadeRuntime::load(BOOK, &bad.to_string(), CLOCK, 7)
        .err()
        .unwrap()
        .contains("fingerprint"));
}
