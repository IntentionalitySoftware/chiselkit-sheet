//! Unit tests of the oracle-side non-finite complex text rule (register::complex_text_rewrite,
//! docs/contracts/m9.md §3) and its composition with the cancellation rule.

use crate::register::{complex_text_rewrite, Cancellation};
use ironcalc_base::{cell::CellValue, types::CellType, Model};

fn value(model: &Model, row: i32, col: i32) -> String {
    match (
        model.get_cell_type(0, row, col).unwrap(),
        model.get_cell_value_by_index(0, row, col).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => "blank".into(),
        (CellType::Number, CellValue::Number(n)) => format!("number {:016x}", n.to_bits()),
        (CellType::Text, CellValue::String(s)) => format!("text {s}"),
        (CellType::ErrorValue, CellValue::String(s)) => format!("error {s}"),
        (CellType::LogicalValue, CellValue::Boolean(b)) => format!("boolean {b}"),
        bad => panic!("inconsistent cell {bad:?}"),
    }
}

/// Column A of a book holding `inputs` in rows 1.., with `context` (row, col, input) first.
fn column(context: &[(i32, i32, &str)], inputs: &[String], rule: bool) -> (Vec<String>, usize) {
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    let mut cancellation = Cancellation::new(rule);
    for &(row, col, input) in context {
        cancellation
            .set_input_with(&mut model, 0, row, col, input, false)
            .unwrap();
    }
    for (i, input) in inputs.iter().enumerate() {
        cancellation
            .set_input_with(&mut model, 0, i as i32 + 1, 1, input, false)
            .unwrap();
    }
    cancellation.evaluate(&mut model);
    let values = (1..=inputs.len() as i32).map(|r| value(&model, r, 1)).collect();
    (values, cancellation.snapped().count())
}

fn one(context: &[(i32, i32, &str)], formula: &str, rule: bool) -> String {
    column(context, &[formula.to_owned()], rule).0.remove(0)
}

const TIERS: [(i32, i32, &str); 2] = [(1, 3, "-356"), (2, 3, "1")];

#[test]
fn wraps_every_complex_text_call_and_nothing_else() {
    for f in [
        "=IMSUM(1,2)",
        "=imsum(1,2)",
        "=_xlfn.IMSECH(400)",
        "=1+COMPLEX(1,2)",
        "=IF(A2>0,IMSECH(A1),A1)",
        "=IMSUM(1,2",
    ] {
        assert!(complex_text_rewrite(f).is_some(), "{f}");
    }
    for f in [
        "=IMREAL(A1)",
        "=IMABS(\"1+i\")",
        "=\"IMSUM(1)\"",
        "='IMSUM(x'!A1",
        "=IMSUMX(1)",
        "=LET(imsum,1,imsum)",
        "=_cnt+IMSUM(1)",
        "=SUM(1)",
        "IMSUM(1,2)",
    ] {
        assert_eq!(complex_text_rewrite(f), None, "{f}");
    }
    let nested = complex_text_rewrite("=IMSUM(IMSECH(A1),1)").unwrap();
    assert!(nested.contains("LET(_cnta,IMSECH(A1),") && nested.contains("LET(_cntb,IMSUM(LET(_cnta"));
}

#[test]
fn non_finite_text_becomes_num_and_finite_text_stays_pristine() {
    let poles = [
        ("=IMLN(0)", "text -inf"),
        ("=IMLOG10(0)", "text -inf"),
        ("=IMLOG2(0)", "text -inf"),
        ("=IMCOT(0)", "text inf"),
        ("=IMCSC(0)", "text NaNNaNi"),
        ("=IMCSCH(0)", "text NaNNaNi"),
        ("=IMSUM(1E308,1E308)", "text inf"),
        ("=IMDIV(2,-1E308)", "text NaN"),
        ("=IMEXP(9007199254740992)", "text infNaNi"),
    ];
    for (f, raw) in poles {
        assert_eq!(one(&[], f, false), raw, "{f}");
        assert_eq!(one(&[], f, true), "error #NUM!", "{f}");
    }
    let finite: Vec<String> = [
        "=IMSECH(5)",
        "=IMCSCH(1)",
        "=IMSUM(\"1+2i\",\"3\")",
        "=IMSECH(355)",
        "=IMSECH(-355)",
        "=IMSECH(\"356j\")",
        "=IMSECH(COMPLEX(-400,2,\"j\"))",
        "=COMPLEX(1,-1,\"j\")",
        "=IMSUM(IMSECH(C9),\"3\")",
    ]
    .map(String::from)
    .into();
    let (raw, _) = column(&[], &finite, false);
    let (rule, snapped) = column(&[], &finite, true);
    assert_eq!(rule, raw);
    assert_eq!(snapped, 0, "a finite IM* result is never rewritten");
    assert!(raw.iter().all(|v| v.starts_with("text ") && !v.contains('n')), "{raw:?}");
}

#[test]
fn hyperbolic_overflow_falls_back_to_the_finite_value_and_dependents_follow() {
    let cases = [
        ("=IMSECH(356)", "text 4.92259876162944E-155"),
        ("=IMSECH(-356)", "text 4.92259876162944E-155"),
        ("=IMSECH(400)", "text 3.83033919342801E-174"),
        ("=IMCSCH(356)", "text 4.92259876162944E-155"),
        ("=IMCSCH(-400)", "text -3.83033919342801E-174"),
        ("=IF(C2>0,IMSECH(C1),C1)", "text 4.92259876162944E-155"),
        ("=imsech($C$1)", "text 4.92259876162944E-155"),
        ("=SUM(IMSECH(C1),B1)", "number 1fe51ed2b7944233"),
        ("=IMREAL(IMSECH(400))", "number 1bee50c483c04dca"),
        ("=IFERROR(IMLN(0),\"pole\")", "text pole"),
        ("=ISERROR(IMCOT(0))", "boolean true"),
    ];
    for (f, want) in cases {
        assert_ne!(one(&TIERS, f, false), want, "{f} is already right in pristine");
        assert_eq!(one(&TIERS, f, true), want, "{f}");
    }
}

fn sign(x: f64) -> f64 {
    if x > 0.0 {
        1.0
    } else if x < 0.0 {
        -1.0
    } else {
        0.0
    }
}

/// docs/contracts/m9.md §3, in that order.
fn pinned(csch: bool, x: f64, y: f64) -> (f64, f64) {
    let s = (-x.abs()).exp();
    let c = 1.0 + s * s;
    let h = sign(x) * (1.0 - s * s);
    let k = y.cos();
    let n = y.sin();
    let (a, b) = if csch { (h, c) } else { (c, h) };
    let d = a * a * k * k + b * b * n * n;
    (2.0 * s * a * k / d, -2.0 * s * b * n / d)
}

#[test]
fn fallback_is_the_pinned_f64_sequence_bit_for_bit() {
    let mut inputs = Vec::new();
    let mut expected = Vec::new();
    for csch in [false, true] {
        for y in [0.0, 0.5, -3.0, 1e-5] {
            for x in (-500..500).step_by(3) {
                let name = if csch { "IMCSCH" } else { "IMSECH" };
                inputs.push(format!("={name}(COMPLEX({x},{y:E},\"j\"))"));
                let (re, im) = pinned(csch, x as f64, y);
                expected.push(format!("=COMPLEX({re:E},{im:E},\"j\")"));
            }
        }
    }
    let (raw, _) = column(&[], &inputs, false);
    let (rule, _) = column(&[], &inputs, true);
    let (pinned, _) = column(&[], &expected, false);
    let mut fallbacks = 0;
    for i in 0..inputs.len() {
        if raw[i].contains("NaN") || raw[i].contains("inf") {
            fallbacks += 1;
            assert_eq!(rule[i], pinned[i], "{}", inputs[i]);
        } else {
            assert_eq!(rule[i], raw[i], "{}", inputs[i]);
        }
    }
    assert!(fallbacks >= 150, "only {fallbacks} overflowing cases");
}

#[test]
fn rules_compose_whichever_fires_first() {
    let book = |rule| {
        column(
            &[],
            &[
                "=0.5-0.4-0.1".into(),
                "=IMCSCH(A1)".into(),
                "=IMREAL(IMSECH(400))*1E174-3.83033919342801".into(),
                "=IMSUM(IMSECH(400),1)-1".into(),
            ],
            rule,
        )
        .0
    };
    let (raw, rule) = (book(false), book(true));
    assert!(raw[1].starts_with("text -3602"), "{raw:?}");
    assert_eq!(raw[2], "error #NUM!");
    assert_eq!(
        rule,
        [
            "number 0000000000000000",
            "error #NUM!",
            "number 0000000000000000",
            "number 0000000000000000"
        ]
    );
}

/// The wiring probes of tests/m9/nan_render.py and the cancellation probe, through the M1 oracle,
/// over two evaluations (a rewritten cell must keep its value on the next batch).
#[test]
fn m1_oracle_applies_both_rules_across_batches() {
    use crate::{oracle::Oracle, Cell, Value, Workbook};
    let at = |row| Cell {
        sheet: 0,
        row,
        column: 1,
    };
    let mut oracle = Oracle::empty().unwrap();
    for (row, input) in [(1, "=IMSUM(1E308,1E308)"), (2, "=IMSECH(-401)"), (3, "=0.7+0.1-0.8")] {
        oracle.write(at(row), input).unwrap();
    }
    let want = [
        Value::Error("#NUM!".into()),
        Value::Text("1.40910304197537E-174".into()),
        Value::Number(0),
    ];
    for batch in 0..2 {
        oracle.evaluate().unwrap();
        for (row, want) in (1..).zip(&want) {
            assert_eq!(&oracle.read(at(row)).unwrap(), want, "batch {batch} A{row}");
        }
        oracle.write(at(9), "1").unwrap();
    }
}
