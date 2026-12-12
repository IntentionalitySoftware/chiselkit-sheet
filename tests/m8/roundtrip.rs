use diff_harness::{Cell, Oracle, Value, Workbook};
use ironcalc_base::expressions::{
    lexer::LexerMode,
    parser::{
        new_parser_english,
        stringify::{to_excel_string, to_rc_format},
        Node,
    },
    types::CellReferenceRC,
};
use proptest::{
    prelude::*,
    test_runner::{Config, RngSeed, TestCaseResult, TestRunner},
};

fn evaluate(formula: &str) -> Value {
    let mut book = Oracle::empty().unwrap();
    let cell = |row, column| Cell {
        sheet: 0,
        row,
        column,
    };
    for row in 1..=2 {
        for column in 1..=2 {
            book.write(cell(row, column), "1").unwrap();
        }
    }
    book.write(cell(4, 4), &format!("={formula}")).unwrap();
    book.evaluate().unwrap();
    book.read(cell(4, 4)).unwrap()
}

fn roundtrip(source: &str) -> TestCaseResult {
    let expected = evaluate(source);
    let ctx = CellReferenceRC {
        sheet: "Sheet1".into(),
        row: 4,
        column: 4,
    };
    let mut parser = new_parser_english(vec![ctx.sheet.clone()], vec![], Default::default());
    let tree = parser.parse(source, &ctx);
    prop_assert!(
        !matches!(tree, Node::ParseErrorKind { .. }),
        "invalid source: {}",
        source
    );
    let excel = to_excel_string(&tree, &ctx);
    prop_assert_eq!(evaluate(&excel), expected, "{} -> {}", source, excel);
    prop_assert_eq!(
        &parser.parse(&excel, &ctx),
        &tree,
        "{} -> {}",
        source,
        excel
    );
    let internal = to_rc_format(&tree);
    parser.set_lexer_mode(LexerMode::R1C1);
    prop_assert_eq!(
        parser.parse(&internal, &ctx),
        tree,
        "{} -> {}",
        source,
        internal
    );
    Ok(())
}

#[test]
fn grouping_regressions() {
    for (source, expected) in [
        (r#""x"&(1<(2<3))"#, Value::Text("xTRUE".into())),
        ("1+(2&3)", Value::Number(24.0_f64.to_bits())),
        (r#""x"&((1&2)*3)"#, Value::Text("x36".into())),
        ("1+(1e16-1e16)", Value::Number(1.0_f64.to_bits())),
        ("-(1*2)^2", Value::Number(4.0_f64.to_bits())),
        ("SUM(A1:(B2:B2))", Value::Number(4.0_f64.to_bits())),
        ("SUM((B2):A1)", Value::Number(0.0_f64.to_bits())),
    ] {
        assert_eq!(evaluate(source), expected, "{source}");
        roundtrip(source).unwrap();
    }
}

#[test]
fn expression_trees() {
    let leaves = prop::sample::select(vec![
        "0",
        "1",
        "2",
        "3",
        "10",
        "1e16",
        "TRUE",
        "FALSE",
        "\"x\"",
        "\"2\"",
        "A1",
        "$B$2",
        "SUM(A1:B2)",
        "SUM((A1:A2 A1):B2)",
        "SUM(A1:B2 (B1:B2 A2:B2))",
    ])
    .prop_map(str::to_owned);
    let trees = leaves.prop_recursive(5, 36, 2, |child| {
        let binary = prop::sample::select(vec![
            "<", ">", "=", "<>", "<=", ">=", "&", "+", "-", "*", "/", "^",
        ]);
        prop_oneof![
            1 => child.clone().prop_map(|x| format!("(-{x})")),
            1 => child.clone().prop_map(|x| format!("({x}%)")),
            6 => (child.clone(), binary, child).prop_map(|(a, op, b)| format!("({a}{op}{b})")),
        ]
    });
    let seed = std::env::var("M8_SEED").map_or(7608, |s| s.parse().unwrap());
    let mut runner = TestRunner::new(Config {
        cases: 1024,
        rng_seed: RngSeed::Fixed(seed),
        failure_persistence: None,
        ..Config::default()
    });
    runner
        .run(&trees, |s| roundtrip(&s))
        .unwrap_or_else(|e| panic!("M8_SEED={seed}: {e}"));
}
