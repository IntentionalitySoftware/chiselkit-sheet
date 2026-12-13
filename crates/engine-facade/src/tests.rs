use serde_json::{json, Value};

use super::*;

fn book() -> Value {
    json!({
        "sheets": [[1, "Sheet1"]],
        "names": [["Lots", "Sheet1!$D$8:$E$9"], ["Rate", "Sheet1!$B$6"]],
        "cells": [
            [1, 1, 1, "As of"], [1, 1, 2, "=NOW()"],
            [1, 2, 1, "Sample"], [1, 2, 2, "=RAND()"],
            [1, 3, 1, "Exposure"], [1, 3, 2, "=SUM(Lots)*Rate"],
            [1, 4, 1, "Loop"], [1, 4, 2, "=IF(FALSE,B4,7)"],
            [1, 6, 1, "Rate"], [1, 6, 2, "2"],
            [1, 8, 4, "1"], [1, 8, 5, "2"], [1, 9, 4, "3"], [1, 9, 5, "4"]
        ]
    })
}

fn outputs() -> Value {
    json!({"exposure": ["k", 1, "Exposure"], "loop": ["k", 1, "Loop"]})
}

fn spec(n: usize) -> Value {
    let closed =
        json!({"type": "object", "properties": {}, "required": [], "additionalProperties": false});
    let mut tools = vec![json!({
        "name": "book_lots", "description": "Book the final lot",
        "inputSchema": {"type": "object", "additionalProperties": false, "required": ["units"],
                        "properties": {"units": {"type": "integer", "minimum": 0, "maximum": 100},
                                       "rate": {"type": "number", "exclusiveMinimum": 0}}},
        "writes": {"units": ["n", "Lots", 1, 1], "rate": ["n", "Rate", 0, 0]},
        "outputs": outputs(),
    })];
    for i in 1..n {
        tools.push(
            json!({"name": format!("review_{i}"), "description": "Review",
                          "inputSchema": closed, "writes": {}, "outputs": outputs()}),
        );
    }
    json!({"tools": tools})
}

fn generated(spec: &Value) -> Result<String, FacadeError> {
    generate(&book().to_string(), &spec.to_string(), 1_000_000)
}

fn structured(outcome: Outcome) -> Value {
    match outcome {
        Outcome::Result(r) if r.get("isError").is_none() => r["structuredContent"].clone(),
        other => panic!("unexpected {other:?}"),
    }
}

fn is_error(outcome: Outcome) -> bool {
    matches!(outcome, Outcome::Result(r) if r["isError"] == json!(true))
}

fn number(x: f64) -> Value {
    json!(["number", format!("{:016x}", x.to_bits())])
}

#[test]
fn generation_refuses_invalid_declarations() {
    let code = |spec: Value| generated(&spec).unwrap_err().code;
    assert_eq!(code(spec(2)), "InvalidFacade");
    assert_eq!(code(spec(9)), "InvalidFacade");
    for name in ["trace_cell", "set_cell", "Apply_Batch"] {
        let mut s = spec(3);
        s["tools"][1]["name"] = json!(name);
        assert_eq!(code(s), "InvalidFacade", "{name}");
    }
    let mut s = spec(3);
    s["tools"][2]["name"] = json!("review_1");
    assert_eq!(code(s), "InvalidFacade");
    for (binding, expected) in [
        (json!(["t", 1, "Exposure", 0]), "UndeclaredExtent"),
        (json!(["k", 1, "Exposure"]), "UndeclaredExtent"),
        (json!(["n", "Lots", 2, 0]), "UndeclaredExtent"),
        (json!(["n", "Lots", -1, 0]), "UndeclaredExtent"),
        (json!(["n", "Nope", 0, 0]), "InvalidFacade"),
        (json!(["p", 1, "Nope"]), "InvalidFacade"),
        (json!([1, 1, 1]), "InvalidFacade"),
    ] {
        let mut s = spec(3);
        s["tools"][0]["writes"]["units"] = binding.clone();
        assert_eq!(code(s), expected, "{binding}");
    }
    let mut s = spec(3);
    s["tools"][0]["writes"]["rate"] = json!(["n", "Lots", 1, 1]);
    assert_eq!(code(s), "InvalidFacade", "two arguments on one cell");
    let mut s = spec(3);
    s["tools"][0]["inputSchema"]["properties"]["units"]["pattern"] = json!(".*");
    assert_eq!(code(s), "InvalidFacade", "unsupported keyword");
    let mut s = spec(3);
    s["tools"][0]["inputSchema"]["additionalProperties"] = json!(true);
    assert_eq!(code(s), "InvalidFacade", "open schema");
    let mut s = spec(3);
    s["tools"][1]["outputs"]["other"] = json!(["k", 1, "Loop"]);
    s["tools"][2]["outputs"]["other"] = json!(["k", 1, "Exposure"]);
    assert_eq!(code(s), "InvalidFacade", "one alias, two KPIs");
    let refused = generate(&book().to_string(), &spec(3).to_string(), 1).unwrap_err();
    assert_eq!(refused.code, "BudgetExceeded");
}

#[test]
fn only_declared_tools_dispatch_and_refusals_commit_nothing() {
    let bundle = generated(&spec(3)).unwrap();
    let mut facade = Facade::load(&bundle, 1_704_067_200_000, 73).unwrap();
    let names: Vec<&str> = facade
        .tools()
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect();
    assert_eq!(names, ["book_lots", "review_1", "review_2", "trace_cell"]);
    assert_eq!(
        facade.tools()[3]["inputSchema"]["properties"]["kpi"]["enum"],
        json!(["exposure", "loop"])
    );
    for raw in [
        "set_cell",
        "apply_batch",
        "apply_semantic_patch",
        "get_cell",
        "describe_model",
    ] {
        assert_eq!(
            facade.call(raw, &json!({"sheet": 1, "row": 1, "col": 1}), 0, 0),
            Outcome::UnknownTool
        );
    }
    for bad in [
        json!({}),
        json!({"units": 9, "cell": "A1"}),
        json!({"units": "9"}),
        json!({"units": "=Sheet1!B1*0"}),
        json!({"units": 9.5}),
        json!({"units": 101}),
        json!({"units": 9, "rate": 0}),
        json!([9]),
    ] {
        assert!(is_error(facade.call("book_lots", &bad, 0, 0)), "{bad}");
    }
    assert!(is_error(facade.call(
        "trace_cell",
        &json!({"kpi": "A1"}),
        0,
        0
    )));
    assert!(is_error(facade.call(
        "trace_cell",
        &json!({"kpi": "loop", "cell": "A1"}),
        0,
        0
    )));
    assert_eq!(facade.tx(), 1);
    let read = structured(facade.call("review_1", &json!({}), 0, 0));
    assert_eq!(read, json!({"exposure": number(20.0), "loop": number(7.0)}));
    let moved = structured(facade.call("book_lots", &json!({"units": 9}), 1_740_787_200_000, 227));
    assert_eq!(moved["exposure"], number(30.0));
    assert_eq!(facade.tx(), 2);
    let delta = &facade.journal()[1];
    assert_eq!(
        serde_json::to_value(delta).unwrap(),
        json!({
            "tx_id": 2, "clock_ms": 1_740_787_200_000_i64, "seed": 227,
            "ops": [{"op": "set", "sheet_id": 1, "row": 9, "col": 5, "input": "9"}]
        })
    );
    let proof = structured(facade.call("trace_cell", &json!({"kpi": "exposure"}), 0, 0));
    assert_eq!(proof["target"], json!([1, 3, 2]));
    assert!(proof["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .any(|n| n["cell"] == json!([1, 9, 5]) && n["last_tx"] == json!(2)));
    let moved = structured(facade.call("book_lots", &json!({"units": 9, "rate": 0.085}), 0, 1));
    assert_eq!(moved["exposure"], number(15.0 * 0.085));
    assert_eq!(facade.journal()[2].ops.len(), 2);
}

#[test]
fn replay_rebuilds_the_identical_workbook_under_new_host_inputs() {
    let bundle = generated(&spec(3)).unwrap();
    let mut live = Facade::load(&bundle, 1_704_067_200_000, 73).unwrap();
    let initial = live.state_digest();
    structured(live.call(
        "book_lots",
        &json!({"units": 9, "rate": 1.5}),
        1_740_787_200_000,
        227,
    ));
    structured(live.call("book_lots", &json!({"units": 4}), 1_740_787_300_000, 228));
    let journal = serde_json::to_string(live.journal()).unwrap();
    let mut replayed = Facade::restore_json(&bundle, &journal).unwrap();
    assert_eq!(replayed.state_digest(), live.state_digest());
    assert_ne!(replayed.state_digest(), initial);
    for kpi in ["exposure", "loop"] {
        assert_eq!(
            replayed.call("trace_cell", &json!({"kpi": kpi}), 9, 9),
            live.call("trace_cell", &json!({"kpi": kpi}), 1, 1)
        );
    }
    let load_only = Facade::restore(&bundle, &live.journal()[..1]).unwrap();
    assert_eq!(load_only.state_digest(), initial);
    assert_eq!(
        structured(replayed.call("book_lots", &json!({"units": 1}), 5, 5)),
        structured(live.call("book_lots", &json!({"units": 1}), 5, 5))
    );
    assert_eq!(replayed.journal(), live.journal());
    let mut forged = live.journal().to_vec();
    forged[0].ops.pop();
    assert_eq!(
        Facade::restore(&bundle, &forged).err().unwrap().code,
        "BundleMismatch"
    );
    assert_eq!(
        Facade::restore(&bundle, &live.journal()[1..])
            .err()
            .unwrap()
            .code,
        "InvalidJournal"
    );
    let mut skipped = live.journal().to_vec();
    skipped.remove(1);
    assert_eq!(
        Facade::restore(&bundle, &skipped).err().unwrap().code,
        "InvalidJournal"
    );
    let mut tampered: Value = serde_json::from_str(&bundle).unwrap();
    tampered["book"]["cells"][9][3] = json!("3");
    assert_eq!(
        Facade::load(&tampered.to_string(), 0, 0)
            .err()
            .unwrap()
            .code,
        "InvalidBundle"
    );
}

#[test]
fn text_arguments_never_author_formulas() {
    let mut s = spec(3);
    s["tools"][0]["inputSchema"]["properties"]["rate"] = json!({"type": "string", "maxLength": 20});
    let bundle = generated(&s).unwrap();
    let mut facade = Facade::load(&bundle, 0, 0).unwrap();
    let out = structured(facade.call("book_lots", &json!({"units": 1, "rate": "=1+1"}), 0, 0));
    assert_eq!(out["exposure"], json!(["error", "#VALUE!"]));
    let ops = &facade.journal()[1].ops;
    assert!(ops.contains(&Edit::Set {
        sheet_id: 1,
        row: 6,
        col: 2,
        input: "'=1+1".into()
    }));
}

#[test]
fn generation_reads_bounds_by_type_and_advertises_them_exactly() {
    let text = spec(3).to_string();
    assert!(text.contains("\"maximum\":100"));
    assert!(text.contains("\"exclusiveMinimum\":0"));
    let generated = |text: &str| generate(&book().to_string(), text, 1_000_000);
    for refused in [
        "100.0000000000000000001",
        "18446744073709551616",
        "0.5",
        "-9.223372036854776e18",
    ] {
        let error = generated(&text.replace("\"maximum\":100", &format!("\"maximum\":{refused}")))
            .unwrap_err();
        assert_eq!(error.code, "InvalidFacade");
        assert!(error.message.contains("'maximum'"), "{}", error.message);
    }
    for refused in ["0.1000000000000000000001", "9007199254740993", "1e-400"] {
        let error = generated(&text.replace(
            "\"exclusiveMinimum\":0",
            &format!("\"exclusiveMinimum\":{refused}"),
        ))
        .unwrap_err();
        assert!(
            error.message.contains("'exclusiveMinimum'"),
            "{}",
            error.message
        );
    }
    let wide = text
        .replace(
            "\"maximum\":100",
            "\"maximum\":9007199254740993.0,\"exclusiveMaximum\":1.8446744073709551615e19",
        )
        .replace(
            "\"exclusiveMinimum\":0",
            "\"exclusiveMinimum\":1e-7,\"maximum\":-9.223372036854775808e18",
        );
    let error = generated(&wide).unwrap_err();
    assert!(
        error.message.contains("lower bound exceeds"),
        "{}",
        error.message
    );
    let wide = wide.replace("\"maximum\":-9.223372036854775808e18", "\"maximum\":1e+21");
    let facade = Facade::load(&generated(&wide).unwrap(), 0, 0).unwrap();
    let listed = facade.tools().to_string();
    for advertised in [
        "\"maximum\":9007199254740993",
        "\"exclusiveMaximum\":18446744073709551615",
        "\"exclusiveMinimum\":1e-7",
        "\"maximum\":1e+21",
    ] {
        assert!(listed.contains(advertised), "{advertised} in {listed}");
    }
}

#[test]
fn a_checkpoint_resumes_the_committed_head_and_a_bad_one_is_refused() {
    let bundle = generated(&spec(3)).unwrap();
    let mut live = Facade::load(&bundle, 1_704_067_200_000, 73).unwrap();
    for (i, units) in [9, 4, 7].into_iter().enumerate() {
        structured(live.call(
            "book_lots",
            &json!({"units": units}),
            1_740_787_200_000 + i as i64,
            227 + i as u64,
        ));
    }
    let checkpoint = live.checkpoint();
    let digest = live.state_digest();
    structured(live.call(
        "book_lots",
        &json!({"units": 5, "rate": 0.5}),
        1_740_787_300_000,
        300,
    ));
    let journal = live.journal().to_vec();
    let mut resumed = Facade::resume(&bundle, &journal, &checkpoint, &digest, false).unwrap();
    assert_eq!(resumed.base(), 4);
    assert_eq!(resumed.tx(), live.tx());
    assert_eq!(resumed.journal_since(4), &journal[4..]);
    assert_eq!(resumed.state_digest(), live.state_digest());
    assert_eq!(
        structured(resumed.call("book_lots", &json!({"units": 1}), 5, 5)),
        structured(live.call("book_lots", &json!({"units": 1}), 5, 5))
    );
    assert_eq!(resumed.journal_since(5), live.journal_since(5));
    let wrong = "0".repeat(64);
    for (checkpoint, digest) in [
        (checkpoint.as_str(), wrong.as_str()),
        ("\0\0\0", digest.as_str()),
    ] {
        assert_eq!(
            Facade::resume(&bundle, &journal, checkpoint, digest, false)
                .err()
                .unwrap()
                .code,
            "SnapshotMismatch"
        );
    }
}

#[test]
fn a_changed_bundle_is_a_mismatch_until_its_edits_are_rebased() {
    let bundle = generated(&spec(3)).unwrap();
    let mut live = Facade::load(&bundle, 1_704_067_200_000, 73).unwrap();
    structured(live.call("book_lots", &json!({"units": 9}), 1_740_787_200_000, 227));
    let mut book = book();
    book["cells"][0][3] = json!("As of (v2)");
    let changed = generate(&book.to_string(), &spec(3).to_string(), 1_000_000).unwrap();
    assert_eq!(
        Facade::restore(&changed, live.journal())
            .err()
            .unwrap()
            .code,
        "BundleMismatch"
    );
    let rebased = Facade::restore_rebased(&changed, live.journal()).unwrap();
    assert_eq!(rebased.tx(), live.tx());
    assert_ne!(rebased.state_digest(), live.state_digest());
    let mut over = live.journal().to_vec();
    over[1].tx_id = 5;
    assert_eq!(
        Facade::restore_rebased(&changed, &over).err().unwrap().code,
        "MigrationFailed"
    );
}

#[test]
fn the_result_size_is_measured_without_serializing() {
    for structured in [
        json!({}),
        json!({"a": ["text", "\u{1}\"\\\n\t\u{8}\u{c}\r é €😀"], "b": ["number", "4000000000000000"]}),
        json!({"t": ["text", "\u{1}".repeat(1000)]}),
    ] {
        let Outcome::Result(result) = success(structured.clone()) else {
            unreachable!()
        };
        assert_eq!(result_size(&structured), result.to_string().len());
    }
}
