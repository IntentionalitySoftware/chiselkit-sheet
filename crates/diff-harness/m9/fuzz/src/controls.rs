//! Oracle-side controls: the same checker against mock engines. Every seeded
//! fault must be detected and a clean mock must pass.

use crate::check;
use crate::engine::Engine;
use crate::guard;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::process::Command;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Fault {
    None,
    Panic,
    NanNumber,
    InfNumber,
    NanText,
    InfText,
    SpillNan,
    Sleep,
    Alloc,
}

struct Mock {
    fault: Fault,
    trigger: Box<dyn Fn(&str) -> bool>,
    resets: u32,
}

const ONE: &str = "3ff0000000000000";

fn block(values: Value) -> Value {
    let rows = values.as_array().unwrap().len();
    let cols = values[0].as_array().unwrap().len();
    json!({"ok":{"rows":rows,"cols":cols,"values":values}})
}

impl Engine for Mock {
    fn eval(&mut self, formula: &str) -> Vec<Value> {
        let applied = json!({"ok":{"diff":{"tx_id":"2","changed_inputs":[{"row":1,"col":1,"input":formula}],
            "recomputed_dependents":[{"row":1,"col":1,"after":["number",ONE]}]},"delta":{}}});
        let clean = vec![
            applied.clone(),
            block(json!([
                [["number", ONE], ["blank"]],
                [["blank"], ["blank"]]
            ])),
            block(json!([[
                ["number", ONE],
                ["text", "ok"],
                ["boolean", true],
                ["error", "#NUM!"]
            ]])),
        ];
        if formula.ends_with("()") {
            return vec![json!({"error":"InvalidEdit"})];
        }
        if !(self.trigger)(formula) {
            return clean;
        }
        let a1 = |value: Value| {
            vec![
                applied.clone(),
                block(json!([[value.clone()]])),
                block(json!([[value]])),
            ]
        };
        match self.fault {
            Fault::None => clean,
            Fault::Panic => panic!("mock trap on {formula}"),
            Fault::NanNumber => a1(json!(["number", "7ff8000000000000"])),
            Fault::InfNumber => a1(json!(["number", "fff0000000000000"])),
            Fault::NanText => a1(json!(["text", "NaN"])),
            Fault::InfText => a1(json!(["text", "x-inf"])),
            Fault::SpillNan => vec![
                applied,
                block(json!([
                    [["number", ONE], ["number", ONE]],
                    [["number", ONE], ["number", ONE]],
                    [["number", ONE], ["number", "7ff8000000000001"]]
                ])),
                block(json!([[["number", ONE], ["number", ONE]]])),
            ],
            Fault::Sleep => {
                std::thread::sleep(crate::bound() * 3);
                clean
            }
            Fault::Alloc => {
                let huge = vec![0u8; 24 << 30];
                std::hint::black_box(&huge);
                clean
            }
        }
    }

    fn reset(&mut self) {
        self.resets += 1;
    }
}

fn mock(fault: Fault, trigger: impl Fn(&str) -> bool + 'static) -> Mock {
    Mock {
        fault,
        trigger: Box::new(trigger),
        resets: 0,
    }
}

fn kind_of(fault: Fault) -> &'static str {
    match fault {
        Fault::Panic => "panic",
        Fault::NanNumber | Fault::InfNumber | Fault::SpillNan => "non-finite",
        Fault::NanText | Fault::InfText => "nan-text",
        _ => unreachable!(),
    }
}

pub fn run() -> i32 {
    let names = crate::registry();
    guard::start_watchdog(crate::bound());
    let none = HashSet::new();
    let mut problems = Vec::new();

    let mut clean = mock(Fault::None, |_| true);
    let sweep = check::sweep(&mut clean, &names, 0, &none, false);
    if !sweep.failures.is_empty()
        || sweep.exercised.len() != names.len()
        || sweep.stats.refused.is_empty()
    {
        problems.push(format!(
            "clean mock sweep: {} failures, {} of {} names, refusals {:?}",
            sweep.failures.len(),
            sweep.exercised.len(),
            names.len(),
            sweep.stats.refused
        ));
    } else {
        println!(
            "control clean sweep: pass, {} of {} names, {} cases",
            sweep.exercised.len(),
            names.len(),
            sweep.stats.cases
        );
    }
    let random = check::random(&mut clean, &names, 1, 2000, None, false);
    if random.failure.is_some() || random.stats.cases != 2000 {
        problems.push(format!(
            "clean mock random: {:?} after {} cases",
            random.failure, random.stats.cases
        ));
    } else {
        println!("control clean random: pass, {} cases", random.stats.cases);
    }

    let target = "=MEDIAN(LET(x,ACOS({2}),VSTACK(0,x,1)))";
    for fault in [
        Fault::Panic,
        Fault::NanNumber,
        Fault::InfNumber,
        Fault::NanText,
        Fault::InfText,
        Fault::SpillNan,
    ] {
        let want = kind_of(fault);
        let mut engine = mock(fault, move |f| f == target);
        let sweep = check::sweep(&mut engine, &names, 0, &none, false);
        let got: Vec<_> = sweep
            .failures
            .iter()
            .map(|f| (f.function.as_str(), f.formula.as_str(), f.kind))
            .collect();
        let resets_ok = (fault == Fault::Panic) == (engine.resets == 1);
        if got != vec![("MEDIAN", target, want)]
            || sweep.exercised.len() != names.len()
            || !resets_ok
        {
            problems.push(format!(
                "{fault:?} sweep: got {got:?}, resets {}",
                engine.resets
            ));
        } else {
            println!("control {fault:?} sweep: detected {want} on {target}");
        }
        let mut engine = mock(fault, |f| f.contains("ACOS(") && !f.ends_with("()"));
        let random = check::random(&mut engine, &names, 7, 5000, None, false);
        match random.failure {
            Some(f) if f.kind == want && f.formula.contains("ACOS(") && f.formula.len() <= 40 => {
                println!(
                    "control {fault:?} random: detected {want}, shrunk to {}",
                    f.formula
                )
            }
            other => problems.push(format!("{fault:?} random: {other:?}")),
        }
    }

    let exe = std::env::current_exe().unwrap();
    for (child, code, kind, formula) in [
        ("hang", guard::EXIT_HANG, "hang", "=FACT(1E308)"),
        ("alloc", guard::EXIT_ALLOC, "alloc-abort", "=EXPAND(2,1E9)"),
    ] {
        let out = Command::new(&exe)
            .args(["control-child", child])
            .env("M9_FUZZ_BOUND_MS", "300")
            .output()
            .unwrap();
        let stdout = String::from_utf8_lossy(&out.stdout);
        let line = stdout
            .lines()
            .find(|l| l.starts_with("M9-FATAL "))
            .unwrap_or("");
        let fatal: Value =
            serde_json::from_str(line.trim_start_matches("M9-FATAL ")).unwrap_or(Value::Null);
        if out.status.code() != Some(code) || fatal["kind"] != kind || fatal["formula"] != formula {
            problems.push(format!(
                "{child} child: status {:?}, output {stdout:?}",
                out.status
            ));
        } else {
            println!("control {child}: detected {kind} on {formula} (exit {code})");
        }
    }

    if problems.is_empty() {
        println!("M9 fuzz controls OK");
        0
    } else {
        for p in &problems {
            println!("control FAILED: {p}");
        }
        println!("M9 fuzz controls FAILED: {}", problems.len());
        1
    }
}

/// Fatal controls run in a child process: a mock that sleeps past the bound
/// and one that attempts a 24 GiB allocation under the address-space limit.
pub fn child(which: &str) -> i32 {
    guard::start_watchdog(crate::bound());
    let (fault, formula) = match which {
        "hang" => (Fault::Sleep, "=FACT(1E308)"),
        "alloc" => (Fault::Alloc, "=EXPAND(2,1E9)"),
        _ => return 2,
    };
    let mut engine = mock(fault, |_| true);
    let verdict = check::run_case(&mut engine, "control", 0, "X", formula);
    println!("control child {which} survived: {verdict:?}");
    0
}
