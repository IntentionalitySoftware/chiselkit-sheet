//! cargo run --release -p engine-facade --example bench -- <book.json> <app.facade.json>
use engine_facade::FacadeRuntime;
use serde_json::{json, Value};
use std::time::Instant;

fn pct(mut v: Vec<f64>) -> String {
    v.sort_by(f64::total_cmp);
    let p = |q: f64| v[((v.len() as f64 * q).ceil() as usize).max(1) - 1];
    format!("p50 {:.3} ms p95 {:.3} ms (n={})", p(0.5), p(0.95), v.len())
}

fn time(
    rt: &mut FacadeRuntime,
    n: usize,
    mut f: impl FnMut(&mut FacadeRuntime, usize) -> Value,
) -> Vec<f64> {
    let mut out = Vec::new();
    for i in 0..n + 5 {
        let t = Instant::now();
        let r = f(rt, i);
        let ms = t.elapsed().as_secs_f64() * 1000.0;
        assert_eq!(r["ok"], true, "{r}");
        if i >= 5 {
            out.push(ms);
        }
    }
    out
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let book = std::fs::read_to_string(&args[1]).unwrap();
    let facade = std::fs::read_to_string(&args[2]).unwrap();
    let t = Instant::now();
    let mut rt = FacadeRuntime::load(&book, &facade, 0, 0).unwrap();
    println!("load+compile {:.1} ms", t.elapsed().as_secs_f64() * 1000.0);
    let v = rt.call("get_valuation", &json!({}), 0, 0);
    println!(
        "value_per_share {}",
        v["structured"]["kpis"]["value_per_share"]["value"]
    );
    let d = time(&mut rt, 100, |rt, i| {
        rt.call(
            "set_discount_rate",
            &json!({"wacc_percent": 8.0 + (i % 5) as f64 * 0.5}),
            0,
            0,
        )
    });
    println!("set_discount_rate {}", pct(d));
    let d = time(&mut rt, 50, |rt, i| {
        let g = 0.05 + (i % 3) as f64 * 0.01;
        rt.call(
            "set_growth_assumptions",
            &json!({"revenue_growth": [g, g, g, g, g]}),
            0,
            0,
        )
    });
    println!("set_growth_assumptions {}", pct(d));
    let d = time(&mut rt, 100, |rt, _| {
        rt.call("get_valuation", &json!({}), 0, 0)
    });
    println!("get_valuation {}", pct(d));
    let d = time(&mut rt, 50, |rt, _| {
        rt.call(
            "explain_valuation",
            &json!({"kpi": "value_per_share"}),
            0,
            0,
        )
    });
    let e = rt.call(
        "explain_valuation",
        &json!({"kpi": "value_per_share"}),
        0,
        0,
    );
    println!(
        "explain_valuation {} formula_cells={} truncated={}",
        pct(d),
        e["structured"]["formula_cells"],
        e["structured"]["truncated"]
    );
}
