//! The checker shared by the candidate and the oracle-side controls.

use crate::engine::Engine;
use crate::gen::{self, Shown};
use crate::guard;
use proptest::test_runner::{Config, RngSeed, TestCaseError, TestError, TestRunner};
use serde_json::{json, Value};
use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Mutex;

static PANIC: Mutex<Option<String>> = Mutex::new(None);

/// Panics stand for WASM traps: record the message instead of printing it.
pub fn install_panic_hook() {
    std::panic::set_hook(Box::new(|info| {
        let message = info
            .payload()
            .downcast_ref::<&str>()
            .map(|s| s.to_string())
            .or_else(|| info.payload().downcast_ref::<String>().cloned())
            .unwrap_or_default();
        let at = info
            .location()
            .map(|l| format!(" at {}:{}", l.file(), l.line()))
            .unwrap_or_default();
        *PANIC.lock().unwrap_or_else(|e| e.into_inner()) = Some(format!("{message}{at}"));
    }));
}

#[derive(Clone, Debug, PartialEq)]
pub enum Verdict {
    Evaluated,
    Refused(String),
    Fail { kind: &'static str, detail: String },
}

#[derive(Clone, Debug)]
pub struct Failure {
    pub phase: &'static str,
    pub case: u64,
    pub function: String,
    pub formula: String,
    pub kind: &'static str,
    pub detail: String,
}

impl Failure {
    pub fn json(&self) -> Value {
        json!({"phase":self.phase,"case":self.case,"fn":self.function,"formula":self.formula,
            "kind":self.kind,"detail":self.detail})
    }
}

/// First non-finite number or NaN/inf text anywhere in a response.
pub fn scan(v: &Value) -> Option<(&'static str, String)> {
    match v {
        Value::Array(a) => {
            if a.len() == 2 && a[0] == "number" {
                if let Some(hex) = a[1].as_str() {
                    return match u64::from_str_radix(hex, 16) {
                        Ok(bits) if hex.len() == 16 && f64::from_bits(bits).is_finite() => None,
                        Ok(bits) if hex.len() == 16 => Some((
                            "non-finite",
                            format!("number {hex} ({})", f64::from_bits(bits)),
                        )),
                        _ => Some(("protocol", format!("bad number encoding {hex:?}"))),
                    };
                }
            }
            if a.len() == 2 && a[0] == "text" {
                if let Some(s) = a[1].as_str() {
                    if s.contains("NaN") || s.contains("inf") || s.contains("Infinity") {
                        return Some(("nan-text", format!("text {s:?}")));
                    }
                    return None;
                }
            }
            a.iter().find_map(scan)
        }
        Value::Object(o) => o.values().find_map(scan),
        _ => None,
    }
}

/// Run one formula under the watchdog and judge it.
pub fn run_case(
    engine: &mut dyn Engine,
    phase: &str,
    case: u64,
    function: &str,
    formula: &str,
) -> Verdict {
    let context = json!({"phase":phase,"case":case,"fn":function,"formula":formula}).to_string();
    guard::arm(context[..context.len() - 1].to_string());
    *PANIC.lock().unwrap_or_else(|e| e.into_inner()) = None;
    let outcome = catch_unwind(AssertUnwindSafe(|| engine.eval(formula)));
    guard::disarm();
    let responses = match outcome {
        Ok(r) => r,
        Err(_) => {
            engine.reset();
            let message = PANIC.lock().unwrap_or_else(|e| e.into_inner()).take();
            return Verdict::Fail {
                kind: "panic",
                detail: message.unwrap_or_default(),
            };
        }
    };
    for (i, response) in responses.iter().enumerate() {
        if let Some((kind, detail)) = scan(response) {
            return Verdict::Fail { kind, detail };
        }
        if let Some(code) = response.get("error") {
            if i == 0 {
                return Verdict::Refused(code.as_str().unwrap_or("?").to_string());
            }
            return Verdict::Fail {
                kind: "protocol",
                detail: format!("read refused: {response}"),
            };
        }
        if response.get("ok").is_none() {
            return Verdict::Fail {
                kind: "protocol",
                detail: format!("bad response: {response}"),
            };
        }
    }
    Verdict::Evaluated
}

#[derive(Default, Debug)]
pub struct Stats {
    pub cases: u64,
    pub evaluated: u64,
    pub refused: BTreeMap<String, u64>,
}

impl Stats {
    fn add(&mut self, verdict: &Verdict) {
        self.cases += 1;
        match verdict {
            Verdict::Evaluated => self.evaluated += 1,
            Verdict::Refused(code) => *self.refused.entry(code.clone()).or_default() += 1,
            Verdict::Fail { .. } => (),
        }
    }
}

pub struct SweepResult {
    pub stats: Stats,
    pub failures: Vec<Failure>,
    pub exercised: BTreeSet<String>,
    pub total_cases: u64,
}

/// Every registry function times every hostile tuple and wrapper, in a fixed
/// case order. Failures are collected, not fatal (hangs and allocation aborts
/// end the process; the driver resumes after them).
pub fn sweep(
    engine: &mut dyn Engine,
    names: &[String],
    start: u64,
    skip: &HashSet<String>,
    print: bool,
) -> SweepResult {
    let tuples = gen::sweep_tuples();
    let mut result = SweepResult {
        stats: Stats::default(),
        failures: Vec::new(),
        exercised: BTreeSet::new(),
        total_cases: (names.len() * tuples.len() * gen::SWEEP_WRAPPERS.len()) as u64,
    };
    if print {
        let per_fn = tuples.len() * gen::SWEEP_WRAPPERS.len();
        println!(
            "M9-SWEEP-PLAN {}",
            json!({"per_fn":per_fn,"total_cases":result.total_cases,"start":start})
        );
    }
    let mut case = 0u64;
    for name in names {
        for tuple in &tuples {
            for wrapper in gen::SWEEP_WRAPPERS {
                let this = case;
                case += 1;
                if this < start || skip.contains(name) {
                    continue;
                }
                let formula = gen::sweep_formula(name, tuple, *wrapper);
                let verdict = run_case(engine, "sweep", this, name, &formula);
                result.exercised.insert(name.clone());
                result.stats.add(&verdict);
                if let Verdict::Fail { kind, detail } = verdict {
                    let failure = Failure {
                        phase: "sweep",
                        case: this,
                        function: name.clone(),
                        formula,
                        kind,
                        detail,
                    };
                    if print {
                        println!("M9-FAIL {}", failure.json());
                    }
                    result.failures.push(failure);
                }
            }
        }
    }
    result
}

/// The dimension cases (gen::dimension_cases) from case `start`, in their fixed
/// order. Failures are collected, not fatal, as in the sweep.
pub fn dimensions(engine: &mut dyn Engine, start: u64, print: bool) -> (Stats, Vec<Failure>) {
    let cases = gen::dimension_cases();
    if print {
        println!(
            "M9-DIMS-PLAN {}",
            json!({"total_cases":cases.len(),"start":start})
        );
    }
    let mut stats = Stats::default();
    let mut failures = Vec::new();
    for (case, (name, formula)) in cases.into_iter().enumerate().skip(start as usize) {
        let verdict = run_case(engine, "dims", case as u64, name, &formula);
        stats.add(&verdict);
        if let Verdict::Fail { kind, detail } = verdict {
            let failure = Failure {
                phase: "dims",
                case: case as u64,
                function: name.to_string(),
                formula,
                kind,
                detail,
            };
            if print {
                println!("M9-FAIL {}", failure.json());
            }
            failures.push(failure);
        }
    }
    (stats, failures)
}

pub struct RandomResult {
    pub stats: Stats,
    pub failure: Option<Failure>,
    pub failures: u64,
    pub chunks: u64,
}

/// Random formulas from the proptest strategy, in deterministic chunks of
/// cases (seeded from seed and the chunk number) until the case budget or the
/// deadline runs out. Stops at the first (shrunk) failure.
pub fn random(
    engine: &mut dyn Engine,
    names: &[String],
    seed: u64,
    cases: u64,
    deadline: Option<std::time::Instant>,
    keep_going: bool,
) -> RandomResult {
    const CHUNK: u64 = 256;
    let engine = RefCell::new(engine);
    let stats = RefCell::new(Stats::default());
    let counter = Cell::new(0u64);
    let failures = Cell::new(0u64);
    let mut chunks = 0;
    let strategy = gen::formula(names.len());
    let mut done = 0;
    while done < cases && deadline.map_or(true, |d| std::time::Instant::now() < d) {
        let n = CHUNK.min(cases - done);
        let config = Config {
            cases: n as u32,
            failure_persistence: None,
            rng_seed: RngSeed::Fixed(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) ^ chunks),
            max_shrink_iters: 4096,
            max_shrink_time: 120_000,
            ..Config::default()
        };
        let mut runner = TestRunner::new(config);
        let outcome = runner.run(&strategy, |expr| {
            let formula = format!("={}", Shown { expr: &expr, names });
            let function = match &expr {
                gen::Expr::Call(i, _) => names[*i].as_str(),
                _ => "",
            };
            assert!(gen::depth(&expr) <= 3, "{formula}");
            let case = counter.get();
            counter.set(case + 1);
            let verdict = run_case(
                &mut **engine.borrow_mut(),
                "random",
                case,
                function,
                &formula,
            );
            stats.borrow_mut().add(&verdict);
            match verdict {
                Verdict::Fail { kind, detail } if keep_going => {
                    failures.set(failures.get() + 1);
                    let failure = Failure {
                        phase: "random",
                        case,
                        function: function.to_string(),
                        formula,
                        kind,
                        detail,
                    };
                    println!("M9-FAIL {}", failure.json());
                    Ok(())
                }
                Verdict::Fail { kind, detail } => {
                    Err(TestCaseError::fail(format!("{kind}\u{1f}{detail}")))
                }
                _ => Ok(()),
            }
        });
        chunks += 1;
        done += n;
        if let Err(error) = outcome {
            let (reason, expr) = match error {
                TestError::Fail(reason, expr) => (reason.to_string(), expr),
                TestError::Abort(reason) => panic!("proptest aborted: {reason}"),
            };
            let (kind, detail) = reason.split_once('\u{1f}').unwrap_or(("panic", &reason));
            let kind: &'static str = match kind {
                "panic" => "panic",
                "non-finite" => "non-finite",
                "nan-text" => "nan-text",
                _ => "protocol",
            };
            let function = match &expr {
                gen::Expr::Call(i, _) => names[*i].clone(),
                _ => String::new(),
            };
            return RandomResult {
                stats: stats.into_inner(),
                failure: Some(Failure {
                    phase: "random",
                    case: counter.get(),
                    function,
                    formula: format!("={}", Shown { expr: &expr, names }),
                    kind,
                    detail: detail.to_string(),
                }),
                failures: failures.get() + 1,
                chunks,
            };
        }
    }
    RandomResult {
        stats: stats.into_inner(),
        failure: None,
        failures: failures.get(),
        chunks,
    }
}
