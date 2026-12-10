use engine_core::{Edit, Workbook};

#[cfg(target_arch = "wasm32")]
use wasm_bindgen::prelude::*;

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen]
extern "C" {
    #[wasm_bindgen(js_namespace = performance, js_name = now)]
    fn now_ms() -> f64;
}

const CLOCK: i64 = 1_700_000_000_000;
const SEED: u64 = 42;
const WARMUP: usize = 10;
const SAMPLES: usize = 100;

#[cfg_attr(target_arch = "wasm32", wasm_bindgen)]
pub fn measure(initial_ops: &str) -> Result<String, String> {
    let ops: Vec<Edit> = serde_json::from_str(initial_ops).map_err(|e| e.to_string())?;
    let formulas = ops
        .iter()
        .filter(|op| matches!(op, Edit::Set { input, .. } if input.starts_with('=')))
        .count();
    let mut book = Workbook::new()?;
    book.apply_batch(ops, CLOCK, SEED)?;
    let mut times = Vec::with_capacity(SAMPLES);
    for i in 0..(WARMUP + SAMPLES) {
        let edit = vec![Edit::Set {
            sheet_id: 1,
            row: (i * 97 % 1001 + 1) as i32,
            col: 1,
            input: (1000 + i).to_string(),
        }];
        #[cfg(not(target_arch = "wasm32"))]
        let start = std::time::Instant::now();
        #[cfg(target_arch = "wasm32")]
        let start = now_ms();
        let result = book.apply_batch(edit, CLOCK, SEED);
        #[cfg(not(target_arch = "wasm32"))]
        let elapsed_ms = start.elapsed().as_secs_f64() * 1000.0;
        #[cfg(target_arch = "wasm32")]
        let elapsed_ms = now_ms() - start;
        let (diff, _) = result?;
        if diff.changed_inputs.len() != 1 || diff.recomputed_dependents.is_empty() {
            return Err(format!(
                "edit {i} did not change an input and its dependents"
            ));
        }
        if i >= WARMUP {
            times.push(elapsed_ms);
        }
    }
    times.sort_unstable_by(f64::total_cmp);
    let percentile = |p: usize| times[(times.len() * p).div_ceil(100) - 1];
    Ok(format!(
        "formulas={formulas} samples={SAMPLES} p50_ms={:.3} p95_ms={:.3}",
        percentile(50),
        percentile(95)
    ))
}
