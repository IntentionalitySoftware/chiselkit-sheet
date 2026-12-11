use serde_json::{json, Value};

use super::*;

fn replied(message: &str) -> Value {
    match route(message.as_bytes()) {
        Route::Reply(text) => serde_json::from_str(&text).unwrap(),
        other => panic!("{message}: {other:?}"),
    }
}

fn served(message: &str) -> (Request, Value) {
    match route(message.as_bytes()) {
        Route::Serve {
            request, canonical, ..
        } => (request, serde_json::from_str(&canonical).unwrap()),
        other => panic!("{message}: {other:?}"),
    }
}

#[test]
fn malformed_and_unrepresentable_messages_get_one_answer() {
    let parse =
        json!({"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": "Parse error"}});
    for text in [
        "{not json",
        "{\"a\":1}}",
        "[",
        "\"\\x\"",
        "{\"a\":01}",
        "\u{1}",
    ] {
        assert_eq!(replied(text), parse, "{text}");
    }
    let batch = json!({"jsonrpc": "2.0", "id": null, "error": {"code": -32600, "message": "Invalid request"}});
    assert_eq!(
        replied(r#"[{"jsonrpc":"2.0","id":1,"method":"ping"}]"#),
        batch
    );
    for (text, id) in [
        (
            r#"{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"t","arguments":{"s":"\ud800"}}}"#,
            json!(7),
        ),
        (
            r#"{"jsonrpc":"2.0","id":"x","method":"tools/call","params":{"name":"t","arguments":{"n":1e400}}}"#,
            json!("x"),
        ),
    ] {
        let error = replied(text);
        assert_eq!(error["id"], id);
        assert_eq!(error["error"]["code"], -32602);
        assert_eq!(
            error["error"]["message"],
            "invalid parameters for tools/call"
        );
    }
    let deep = format!(
        r#"{{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{{"name":"t","arguments":{{"n":{}1{}}}}}}}"#,
        "[".repeat(5000),
        "]".repeat(5000)
    );
    assert_eq!(replied(&deep)["error"]["code"], -32602);
    assert_eq!(replied(&deep)["id"], 3);
    assert_eq!(
        route(br#"{"jsonrpc":"2.0","method":"notifications/x","params":{"s":"\ud800"}}"#),
        Route::Silent
    );
    assert_eq!(
        replied(r#"{"jsonrpc":"2.0","id":1e400,"method":"ping","params":{"s":"\ud800"}}"#)["id"],
        Value::Null
    );
    let big = format!(
        r#"{{"jsonrpc":"2.0","id":1,"method":"ping","params":{{"s":"{}"}}}}"#,
        "a".repeat(MAX_MESSAGE)
    );
    assert_eq!(replied(&big)["error"]["message"], "Request too large");
}

#[test]
fn only_the_four_protocol_requests_are_served() {
    assert_eq!(
        route(br#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#),
        Route::Silent
    );
    assert_eq!(
        route(br#"{"jsonrpc":"2.0","id":4,"result":{}}"#),
        Route::Silent
    );
    for method in [
        "resources/list",
        "prompts/list",
        "logging/setLevel",
        "server/discover",
        "set_cell",
        "tasks/get",
    ] {
        let error = replied(&format!(
            r#"{{"jsonrpc":"2.0","id":1,"method":"{method}"}}"#
        ));
        assert_eq!(error["error"], json!({"code": -32601, "message": method}));
    }
    assert_eq!(
        replied(r#"{"jsonrpc":"1.0","id":1,"method":"ping"}"#)["error"]["code"],
        -32600
    );
    assert_eq!(
        replied(r#"{"jsonrpc":"2.0","id":1.5,"method":"ping"}"#)["id"],
        Value::Null
    );
    assert_eq!(
        replied(
            r#"{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"t","arguments":null}}"#
        )["error"]["data"]["detail"],
        "null value not allowed for field `arguments`"
    );
    let (request, canonical) = served(
        r#"{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"t","arguments":{"n":-0.0,"m":9007199254740993,"s":5e-324},"_meta":{"progressToken":1}}}"#,
    );
    let Request::CallTool { name, arguments } = request else {
        panic!()
    };
    assert_eq!(name, "t");
    assert_eq!(
        arguments["n"].as_f64().unwrap().to_bits(),
        (-0.0f64).to_bits()
    );
    assert_eq!(arguments["m"].as_u64(), Some(9_007_199_254_740_993));
    assert_eq!(arguments["s"].as_f64().unwrap().to_bits(), 1);
    assert!(canonical["params"].get("_meta").is_none());
    match route(canonical.to_string().as_bytes()) {
        Route::Serve { request: again, .. } => {
            assert_eq!(again, Request::CallTool { name, arguments })
        }
        other => panic!("{other:?}"),
    }
    assert_eq!(
        served(r#"{"jsonrpc":"2.0","id":"a","method":"tools/list","params":{"cursor":"x"}}"#).0,
        Request::ListTools
    );
}
