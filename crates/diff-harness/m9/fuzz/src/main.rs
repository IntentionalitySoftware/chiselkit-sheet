//! M9 fuzz gate (crash and hang class) over the pristine function registry.
//!
//! m9-fuzz controls                 oracle-side controls on mock engines
//! m9-fuzz candidate [options]      the production session API of the current fork
//!   --phase sweep|dims|random|all  (default all)
//!   --start K --skip F,G      resume the sweep (or dims) after a fatal case (driver use)
//!   --cases N --seconds T     random budget (default M9_FUZZ_CASES or 20000)
//!   --seed S                  default M9_SEED or 9009
//!   --keep-going 1            random phase reports every failure unshrunk (diagnostics)
//! m9-fuzz eval FORMULA...         check single formulas (diagnostics)
//! m9-fuzz registry                 print the registry names (JSON)
//! m9-fuzz session                  print the session shape (context cells, reads) as JSON
//! m9-fuzz cases --phase sweep|dims|random [--seed S] [--cases N]
//!                                  print the generated cases as JSON lines
//!                                  {"phase","case","fn","formula"} (the WASM leg)
//! Env: M9_FUZZ_BOUND_MS (default 2000), M9_FUZZ_AS_BYTES (default 4 GiB),
//! M9_FUZZ_PROGRESS (file holding the running case, for drivers).
//! Exit: 0 pass, 1 failures, 3 hang, 4 allocation abort.

mod check;
mod controls;
mod engine;
mod gen;
mod guard;

use std::collections::{BTreeMap, HashSet};
use std::time::{Duration, Instant};

#[global_allocator]
static ALLOC: guard::Guard = guard::Guard;

include!(concat!(env!("OUT_DIR"), "/registry.rs"));

pub fn registry() -> Vec<String> {
    let names = registry_names();
    assert_eq!(names.len(), REGISTRY_FIELDS);
    let unique: HashSet<_> = names.iter().collect();
    assert_eq!(unique.len(), names.len(), "duplicate registry names");
    assert!(names.iter().all(|n| !n.is_empty() && !n.contains('(')));
    names
}

fn env_u64(key: &str, default: u64) -> u64 {
    std::env::var(key)
        .ok()
        .map(|v| {
            v.parse()
                .unwrap_or_else(|_| panic!("{key}={v:?} is not an integer"))
        })
        .unwrap_or(default)
}

pub fn bound() -> Duration {
    Duration::from_millis(env_u64("M9_FUZZ_BOUND_MS", 2000))
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    guard::limit_address_space(env_u64("M9_FUZZ_AS_BYTES", 4 << 30));
    check::install_panic_hook();
    let mode = args.first().map(String::as_str).unwrap_or("");
    let code = match mode {
        "registry" => {
            println!("{}", serde_json::json!(registry()));
            0
        }
        "controls" => controls::run(),
        "control-child" => controls::child(args.get(1).map(String::as_str).unwrap_or("")),
        "candidate" => candidate(&args[1..]),
        "cases" => cases(&args[1..]),
        "session" => {
            println!("{}", engine::session_json());
            0
        }
        "eval" => {
            guard::start_watchdog(bound());
            let mut engine = engine::Production::default();
            let mut code = 0;
            for (i, formula) in args[1..].iter().enumerate() {
                let verdict = check::run_case(&mut engine, "eval", i as u64, "", formula);
                println!("{formula} -> {verdict:?}");
                if matches!(verdict, check::Verdict::Fail { .. }) {
                    code = guard::EXIT_FAILURES;
                }
            }
            code
        }
        _ => {
            eprintln!("usage: m9-fuzz controls | cases --phase sweep|dims|random [--seed S] [--cases N] | candidate [--phase sweep|dims|random|all] [--start K] [--skip F,G] [--cases N] [--seconds T] [--seed S] | registry");
            2
        }
    };
    std::process::exit(code);
}

fn options<'a>(args: &'a [String], allowed: &[&str]) -> BTreeMap<&'a str, &'a str> {
    let mut options: BTreeMap<&str, &str> = BTreeMap::new();
    let mut it = args.iter();
    while let Some(key) = it.next() {
        let key = key
            .strip_prefix("--")
            .unwrap_or_else(|| panic!("bad argument {key}"));
        let value = it.next().unwrap_or_else(|| panic!("--{key} needs a value"));
        assert!(allowed.contains(&key), "unknown option --{key}");
        options.insert(key, value);
    }
    options
}

/// Print the generated cases, one JSON line each, for drivers that evaluate them
/// on another target: the sweep in its case order, the dimension cases, or `cases`
/// random formulas drawn from the proptest strategy with `seed`.
fn cases(args: &[String]) -> i32 {
    use proptest::strategy::{Strategy, ValueTree};
    use proptest::test_runner::{Config, RngSeed, TestRunner};
    use std::io::Write;
    let options = options(args, &["phase", "seed", "cases"]);
    let names = registry();
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    let mut emit = |phase: &str, case: u64, function: &str, formula: &str| {
        let line = serde_json::json!({"phase":phase,"case":case,"fn":function,"formula":formula});
        writeln!(out, "{line}").unwrap();
    };
    match options.get("phase").copied().unwrap_or("") {
        "sweep" => {
            let mut case = 0;
            for name in &names {
                for tuple in gen::sweep_tuples() {
                    for wrapper in gen::SWEEP_WRAPPERS {
                        emit(
                            "sweep",
                            case,
                            name,
                            &gen::sweep_formula(name, &tuple, *wrapper),
                        );
                        case += 1;
                    }
                }
            }
        }
        "dims" => {
            for (case, (name, formula)) in gen::dimension_cases().into_iter().enumerate() {
                emit("dims", case as u64, name, &formula);
            }
        }
        "random" => {
            let seed: u64 = options
                .get("seed")
                .map_or(env_u64("M9_SEED", 9009), |s| s.parse().unwrap());
            let count: u64 = options.get("cases").map_or(1000, |s| s.parse().unwrap());
            let strategy = gen::formula(names.len());
            let mut runner = TestRunner::new(Config {
                rng_seed: RngSeed::Fixed(seed),
                failure_persistence: None,
                ..Config::default()
            });
            for case in 0..count {
                let expr = strategy.new_tree(&mut runner).unwrap().current();
                assert!(gen::depth(&expr) <= 3);
                let function = match &expr {
                    gen::Expr::Call(i, _) => names[*i].as_str(),
                    _ => "",
                };
                let formula = format!(
                    "={}",
                    gen::Shown {
                        expr: &expr,
                        names: &names
                    }
                );
                emit("random", case, function, &formula);
            }
        }
        other => panic!("cases --phase sweep|dims|random, not {other:?}"),
    }
    0
}

fn candidate(args: &[String]) -> i32 {
    let options = options(
        args,
        &[
            "phase",
            "start",
            "skip",
            "cases",
            "seconds",
            "seed",
            "keep-going",
        ],
    );
    let get = |key: &str, default: u64| {
        options
            .get(key)
            .map(|v| v.parse::<u64>().unwrap())
            .unwrap_or(default)
    };
    let phase = options.get("phase").copied().unwrap_or("all");
    let names = registry();
    if let Ok(path) = std::env::var("M9_FUZZ_PROGRESS") {
        guard::progress_file(&path);
    }
    guard::start_watchdog(bound());
    let mut engine = engine::Production::default();
    let mut failed = false;
    if phase == "sweep" || phase == "all" {
        let start = get("start", 0);
        let skip: HashSet<String> = options
            .get("skip")
            .map(|s| {
                s.split(',')
                    .filter(|s| !s.is_empty())
                    .map(str::to_string)
                    .collect()
            })
            .unwrap_or_default();
        let began = Instant::now();
        let result = check::sweep(&mut engine, &names, start, &skip, true);
        let mut by_fn: BTreeMap<&str, Vec<&check::Failure>> = BTreeMap::new();
        for f in &result.failures {
            by_fn.entry(&f.function).or_default().push(f);
        }
        let summary = serde_json::json!({
            "registry": names.len(), "start": start, "total_cases": result.total_cases,
            "cases": result.stats.cases, "evaluated": result.stats.evaluated,
            "refused": result.stats.refused, "failures": result.failures.len(),
            "failing_functions": by_fn.len(), "seconds": began.elapsed().as_secs_f64(),
            "exercised": result.exercised,
        });
        println!("M9-SWEEP {summary}");
        for (function, failures) in &by_fn {
            let kinds: std::collections::BTreeSet<_> = failures.iter().map(|f| f.kind).collect();
            println!(
                "sweep failure {function}: {} case(s), kinds {:?}, e.g. {} -> {} {}",
                failures.len(),
                kinds,
                failures[0].formula,
                failures[0].kind,
                failures[0].detail
            );
        }
        println!(
            "M9 fuzz sweep: {} of {} registry names exercised, {} cases, {} failures in {} functions",
            result.exercised.len(),
            names.len(),
            result.stats.cases,
            result.failures.len(),
            by_fn.len()
        );
        if start == 0 && skip.is_empty() {
            assert_eq!(
                result.exercised.len(),
                names.len(),
                "sweep must exercise every registry name"
            );
        }
        failed |= !result.failures.is_empty();
    }
    if phase == "dims" || phase == "all" {
        let began = Instant::now();
        let (stats, failures) = check::dimensions(&mut engine, get("start", 0), true);
        let summary = serde_json::json!({
            "cases": stats.cases, "evaluated": stats.evaluated, "refused": stats.refused,
            "failures": failures.len(), "seconds": began.elapsed().as_secs_f64(),
        });
        println!("M9-DIMS {summary}");
        for f in &failures {
            println!(
                "dims failure {}: {} -> {} {}",
                f.function, f.formula, f.kind, f.detail
            );
        }
        failed |= !failures.is_empty();
    }
    if phase == "random" || phase == "all" {
        let seed = get("seed", env_u64("M9_SEED", 9009));
        let cases = get("cases", env_u64("M9_FUZZ_CASES", 20_000));
        let deadline = options
            .get("seconds")
            .map(|s| Instant::now() + Duration::from_secs(s.parse().unwrap()));
        let began = Instant::now();
        let keep_going = get("keep-going", 0) != 0;
        let result = check::random(&mut engine, &names, seed, cases, deadline, keep_going);
        let summary = serde_json::json!({
            "seed": seed, "budget": cases, "cases": result.stats.cases,
            "evaluated": result.stats.evaluated, "refused": result.stats.refused,
            "chunks": result.chunks, "failures": result.failures, "seconds": began.elapsed().as_secs_f64(),
            "failure": result.failure.as_ref().map(check::Failure::json),
        });
        println!("M9-RANDOM {summary}");
        failed |= result.failures > 0;
        if let Some(f) = &result.failure {
            println!("M9-FAIL {}", f.json());
            println!(
                "random failure (shrunk): {} -> {} {}",
                f.formula, f.kind, f.detail
            );
            failed = true;
        }
    }
    if failed {
        guard::EXIT_FAILURES
    } else {
        0
    }
}
