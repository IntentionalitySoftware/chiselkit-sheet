//! Prints, for one WACC change, the raw M2 MutationDiff and the facade reply.
use engine_core::{Edit, Workbook};
use engine_facade::FacadeRuntime;
use serde_json::json;

const BOOK: &str = include_str!("../../../facade/demo/dcf/book.json");
const FACADE: &str = include_str!("../../../facade/demo/dcf/app.facade.json");

fn main() {
    let ops: Vec<Edit> = serde_json::from_str(BOOK).unwrap();
    let mut wb = Workbook::new().unwrap();
    wb.apply_batch(ops, 0, 0).unwrap();
    let (diff, _) = wb
        .apply_batch(
            vec![Edit::Set {
                sheet_id: 2,
                row: 12,
                col: 3,
                input: "0.1".into(),
            }],
            0,
            0,
        )
        .unwrap();
    std::fs::write(
        "/tmp/m6-raw-diff.json",
        serde_json::to_string(&diff).unwrap(),
    )
    .unwrap();
    let mut rt = FacadeRuntime::load(BOOK, FACADE, 0, 0).unwrap();
    let out = rt.call("set_discount_rate", &json!({"wacc_percent": 10}), 0, 0);
    std::fs::write("/tmp/m6-facade-reply.json", out.to_string()).unwrap();
    std::fs::write("/tmp/m6-tools.json", rt.tools_json()).unwrap();
    let out = rt.call("get_valuation", &json!({}), 0, 0);
    std::fs::write("/tmp/m6-get.json", out.to_string()).unwrap();
    let out = rt.call(
        "explain_valuation",
        &json!({"kpi": "value_per_share"}),
        0,
        0,
    );
    std::fs::write("/tmp/m6-explain.json", out.to_string()).unwrap();
}
