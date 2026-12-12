//! Unit tests of the oracle-side cancellation rule (register::final_sum, register::cancellation_rewrite).

use crate::register::{cancellation_rewrite, final_sum, rewrite_cell, Cancellation};
use ironcalc_base::types::{ArrayKind, Cell};
use ironcalc_base::{cell::CellValue, types::CellType, Model};
use std::collections::BTreeMap;

type Values = BTreeMap<(u32, i32, i32), String>;

const SHEET2: &str = "My Sheet";

/// Key sheet under which `book` lists the cells pristine stores as dynamic-array formulas.
const DYNAMIC: u32 = u32::MAX;

/// Context cells every generated formula may read (none of them is rewritten).
const CONTEXT: [(u32, i32, i32, &str); 11] = [
    (0, 1, 2, "0.1"),
    (0, 2, 2, "0.2"),
    (0, 3, 2, "0.3"),
    (0, 4, 2, "abc"),
    (0, 5, 2, "'0.3"),
    (0, 6, 2, "TRUE"),
    (0, 7, 2, "=1/0"),
    (0, 9, 2, "=SUM(B1,B2)"),
    (0, 10, 2, "-0.3"),
    (1, 1, 1, "0.7"),
    (1, 2, 1, "=SUM(A1,-0.4)"),
];

fn value(model: &Model, sheet: u32, row: i32, col: i32) -> String {
    match (
        model.get_cell_type(sheet, row, col).unwrap(),
        model.get_cell_value_by_index(sheet, row, col).unwrap(),
    ) {
        (CellType::Number, CellValue::None) => "blank".into(),
        (CellType::Number, CellValue::Number(n)) => format!("number {:016x}", n.to_bits()),
        (_, CellValue::String(s)) => {
            format!("{:?} {s}", model.get_cell_type(sheet, row, col).unwrap())
        }
        (_, CellValue::Boolean(b)) => format!("boolean {b}"),
        bad => panic!("inconsistent cell {bad:?}"),
    }
}

/// Pristine IronCalc on the context plus `edits` (Sheet1, row, col, input): every populated cell.
fn book(edits: &[(i32, i32, String)], rewrite: bool) -> Values {
    evaluated(edits, rewrite, false)
}

/// Every final sum rewritten, whether or not the rule fires (what the probe copy evaluates).
fn forced(edits: &[(i32, i32, String)]) -> Values {
    evaluated(edits, false, true)
}

fn evaluated(edits: &[(i32, i32, String)], rewrite: bool, force: bool) -> Values {
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    model.add_sheet(SHEET2).unwrap();
    let mut inputs: Vec<(u32, i32, i32, String)> = CONTEXT
        .iter()
        .map(|&(s, r, c, t)| (s, r, c, t.to_owned()))
        .collect();
    inputs.extend(edits.iter().map(|(r, c, t)| (0, *r, *c, t.clone())));
    let mut rule = Cancellation::new(rewrite);
    for (sheet, row, col, input) in &inputs {
        rule.set_input_with(&mut model, *sheet, *row, *col, input, false)
            .unwrap();
    }
    if force {
        for (sheet, row, col, input) in &inputs {
            if cancellation_rewrite(input).is_some() {
                let id = model.workbook.worksheets[*sheet as usize].sheet_id;
                rewrite_cell(&mut model, (id, *row, *col), input);
            }
        }
    }
    rule.evaluate(&mut model);
    model
        .get_all_cells()
        .iter()
        .map(|c| {
            (
                (c.index, c.row, c.column),
                value(&model, c.index, c.row, c.column),
            )
        })
        .filter(|(_, v)| v != "blank")
        .chain(model.get_all_cells().iter().filter_map(|c| {
            let cell = model
                .workbook
                .worksheet(c.index)
                .unwrap()
                .cell(c.row, c.column)?;
            matches!(
                cell.as_ref(),
                Cell::ArrayFormula {
                    kind: ArrayKind::Dynamic,
                    ..
                }
            )
            .then(|| {
                (
                    (DYNAMIC, c.row, c.column + 100 * c.index as i32),
                    "dynamic".to_owned(),
                )
            })
        }))
        .collect()
}

fn a1(formula: &str, rewrite: bool) -> String {
    book(&[(1, 1, formula.to_owned())], rewrite)
        .remove(&(0, 1, 1))
        .unwrap_or_else(|| "blank".into())
}

fn n10(exponent: f64) -> f64 {
    format!("1E{exponent}").parse().unwrap()
}

fn representable_integer(x: f64) -> bool {
    x < 9_007_199_254_740_992.0 && x.trunc() == x
}

/// LibreOffice rtl_math_approxEqual (sal/rtl/math.cxx, master 2026-12).
fn approx_equal(a: f64, b: f64) -> bool {
    if a == b {
        return true;
    }
    if a == 0.0 || b == 0.0 || a.is_sign_negative() != b.is_sign_negative() {
        return false;
    }
    let d = (a - b).abs();
    if !d.is_finite() {
        return false;
    }
    let (a, b) = (a.abs(), b.abs());
    let m = a.min(b);
    let threshold = (m * 2f64.powi(-48)).max(n10(m.log10().floor()) * 5e-15);
    if d >= threshold {
        return false;
    }
    !(representable_integer(a) && representable_integer(b))
}

/// LibreOffice approxSub / approxAdd: does the final operation cancel to zero?
fn fires(a: f64, op: char, b: f64) -> bool {
    match op {
        '-' => ((a < 0.0 && b < 0.0) || (a > 0.0 && b > 0.0)) && approx_equal(a, b),
        _ => ((a < 0.0 && b > 0.0) || (b < 0.0 && a > 0.0)) && approx_equal(a, -b),
    }
}

fn number(text: &str) -> Option<f64> {
    let bits = text.strip_prefix("number ")?;
    Some(f64::from_bits(u64::from_str_radix(bits, 16).unwrap()))
}

const ZERO: &str = "number 0000000000000000";

#[test]
fn splitter_finds_the_final_binary_sum() {
    let split = |f: &str| final_sum(f).map(|(l, op, r)| format!("{l}|{op}|{r}"));
    let cases: &[(&str, Option<&str>)] = &[
        ("0.5-0.4-0.1", Some("0.5-0.4|-|0.1")),
        ("(0.5-0.4-0.1)", Some("0.5-0.4|-|0.1")),
        (" ((0.5-0.4)-0.1) ", Some("(0.5-0.4)|-|0.1")),
        ("1+2*3", Some("1|+|2*3")),
        ("2^-1+3", Some("2^-1|+|3")),
        ("1--1", Some("1|-|-1")),
        ("-1+-2", Some("-1|+|-2")),
        ("1E-5-1E+5", Some("1E-5|-|1E+5")),
        ("1.5e-5+.5E+2", Some("1.5e-5|+|.5E+2")),
        ("E1-5", Some("E1|-|5")),
        ("A1E-5", Some("A1E|-|5")),
        ("50%-1", Some("50%|-|1")),
        ("A1:A3-1", Some("A1:A3|-|1")),
        ("@A1:A3-1", Some("@A1:A3|-|1")),
        ("A1#-1", Some("A1#|-|1")),
        (
            "Sheet1!A1-'My ''x'' Sheet'!B2",
            Some("Sheet1!A1|-|'My ''x'' Sheet'!B2"),
        ),
        ("\"a-b\"-\"c+d\"", Some("\"a-b\"|-|\"c+d\"")),
        ("\"say \"\"-\"\"\"-1", Some("\"say \"\"-\"\"\"|-|1")),
        ("{1,-2;3,4}-{1}", Some("{1,-2;3,4}|-|{1}")),
        ("SUM(1,2)-#N/A", Some("SUM(1,2)|-|#N/A")),
        ("#DIV/0!+1", Some("#DIV/0!|+|1")),
        (
            "Table1[[#This Row],[a-b]]-1",
            Some("Table1[[#This Row],[a-b]]|-|1"),
        ),
        ("1:1-2:2", Some("1:1|-|2:2")),
        ("A1 - B1", Some("A1 |-| B1")),
        ("SUM(A1:A3", None),
        ("1-SUM(A1:A3", Some("1|-|SUM(A1:A3)")),
        ("0.5-0.4-0.1=0", None),
        ("0.5-0.4-0.1&\"\"", None),
        ("1<>2-1", None),
        ("1*(0.5-0.4-0.1)", None),
        ("(0.5-0.4-0.1)*1", None),
        ("(0.5-0.4-0.1)%", None),
        ("-(0.5-0.4-0.1)", None),
        ("+(0.5-0.4-0.1)", None),
        ("ABS(0.5-0.4-0.1)", None),
        ("-1", None),
        ("1E-5", None),
        ("2^-1", None),
        ("(1)(2)", None),
        ("1+", None),
        ("+1", None),
        ("\"unterminated-1", None),
        ("'unterminated-1", None),
        ("(1-2))", None),
        ("{1-2", None),
        ("1-2,3", None),
        ("LET(_cza,1,_cza)-1", Some("LET(_cza,1,_cza)|-|1")),
    ];
    for (body, want) in cases {
        assert_eq!(split(body).as_deref(), *want, "{body:?}");
    }
    assert_eq!(cancellation_rewrite("=LET(_cza,1,_cza)-1"), None);
    assert_eq!(cancellation_rewrite("0.5-0.4-0.1"), None);
    assert_eq!(cancellation_rewrite("'=0.5-0.4-0.1"), None);
    assert!(cancellation_rewrite("=0.5-0.4-0.1").is_some());
}

#[test]
fn rewrite_gives_excel_zero_where_the_final_sum_cancels() {
    for formula in [
        "=0.5-0.4-0.1",
        "=(0.5-0.4-0.1)",
        "=0.1+0.2-0.3",
        "=-0.5+0.4+0.1",
        "=0.5+(-0.4)+(-0.1)",
        "=B3-B9",
        "=B9-B3",
        "=B9+B10",
        "=B10+B9",
        "='My Sheet'!A2-B3",
        "=B5-B9",
        "=B5-SUM(B1,B2)",
    ] {
        let raw = a1(formula, false);
        assert_ne!(raw, ZERO, "{formula} does not leave a residue in pristine");
        assert_eq!(a1(formula, true), ZERO, "{formula}");
    }
    for formula in [
        "=1*(0.5-0.4-0.1)",
        "=(0.5-0.4-0.1)*1",
        "=(0.5-0.4-0.1)+0",
        "=-(0.5-0.4-0.1)",
        "=ABS(0.5-0.4-0.1)",
        "=SUM(0.5,-0.4,-0.1)",
        "=0.5-0.4-0.1&\"\"",
        "=1E15+1-1E15",
        "=B6-B9",
        "=B7-B9",
        "=B4-B3",
        "=B1:B3-B9",
        "={0.3}-B9",
    ] {
        assert_eq!(a1(formula, true), a1(formula, false), "{formula}");
    }
}

/// A seeded expression generator over every token class the splitter handles.
struct Gen(u64);

impl Gen {
    fn next(&mut self) -> u64 {
        self.0 = self
            .0
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        self.0 >> 33
    }

    fn pick<'a>(&mut self, items: &[&'a str]) -> &'a str {
        items[(self.next() % items.len() as u64) as usize]
    }

    fn atom(&mut self) -> String {
        self.pick(&[
            "0.1",
            "0.2",
            "0.3",
            "0.4",
            "0.5",
            "0.7",
            "1",
            "3",
            "0",
            "1E-5",
            "2.5E+3",
            "1E15",
            "1E-300",
            "123456789.125",
            "B1",
            "B2",
            "B3",
            "B4",
            "B5",
            "B6",
            "B7",
            "B8",
            "B9",
            "B10",
            "$B$3",
            "'My Sheet'!A1",
            "'My Sheet'!A2",
            "Sheet1!B2",
            "\"0.3\"",
            "\"x\"",
            "\"a\"\"-b\"",
            "TRUE",
            "FALSE",
            "#N/A",
            "#DIV/0!",
            "{1,2;3,4}",
            "{0.1,0.2}",
            "{0.3}",
            "B1:B3",
            "B1:B1",
            "50%",
            "PI()",
            "INDIRECT(\"B3\")",
            "OFFSET(B1,1,0)",
            "LET(v,B1,v*3)",
            "IF(B6,B3,B1)",
            "SUM(B1:B3)",
            "ABS(-0.3)",
            "1/3",
            "2/3",
            "-B10",
        ])
        .to_owned()
    }

    /// A final sum of two operands that are equal to about 15 digits, in either order and sign.
    fn near(&mut self) -> String {
        let (p, q) = match self.next() % 8 {
            0 => ("0.1+0.2", "0.3"),
            1 => ("B9", "B3"),
            2 => ("1/3*3", "1"),
            3 => ("0.7+0.1", "0.8"),
            4 => ("1.1*1.1", "1.21"),
            5 => ("'My Sheet'!A2", "B3"),
            6 => ("B5", "SUM(0.1,0.2)"),
            _ => ("4.35*100", "435"),
        };
        let (p, q) = if self.next() % 2 == 0 { (p, q) } else { (q, p) };
        match self.next() % 4 {
            0 => format!("{p}-{q}"),
            1 => format!("-{p}+{q}"),
            2 => format!("({p})-({q})"),
            _ => format!("{q}+-({p})"),
        }
    }

    fn expr(&mut self, depth: u32) -> String {
        if depth == 0 || self.next() % 4 == 0 {
            return self.atom();
        }
        let (a, b) = (self.expr(depth - 1), self.expr(depth - 1));
        match self.next() % 16 {
            0..=3 => format!("{a}-{b}"),
            4..=6 => format!("{a}+{b}"),
            7 => format!("{a}*{b}"),
            8 => format!("{a}/{b}"),
            9 => format!("({a}-{b})"),
            10 => format!("-{a}"),
            11 => format!("{a}^2"),
            12 => format!("SUM({a},{b})"),
            13 => format!("{a} - {b}"),
            14 => format!("IFERROR({a},{b})"),
            _ => match self.next() % 4 {
                0 => format!("{a}={b}"),
                1 => format!("{a}&{b}"),
                2 => format!("{a}<{b}"),
                _ => format!("{a}%"),
            },
        }
    }
}

#[test]
fn rewrite_is_pristine_wherever_the_rule_cannot_fire() {
    let mut gen = Gen(0x5eed_f6);
    let (mut identity, mut fired, mut untouched) = (0, 0, 0);
    for _ in 0..3200 {
        let formula = if gen.next() % 6 == 0 {
            format!("={}", gen.near())
        } else {
            format!("={}", gen.expr(3))
        };
        let raw = book(&[(1, 1, formula.clone())], false);
        let rewritten = book(&[(1, 1, formula.clone())], true);
        let all = forced(&[(1, 1, formula.clone())]);
        let Some((l, op, r)) = final_sum(&formula[1..]) else {
            assert_eq!(rewritten, raw, "{formula} is not rewritten");
            assert_eq!(all, raw, "{formula} is not rewritten");
            untouched += 1;
            continue;
        };
        let rebuilt = book(&[(1, 1, format!("=({l}){op}({r})"))], false);
        assert_eq!(
            rebuilt, raw,
            "{formula}: the split ({l}) {op} ({r}) is not the formula"
        );
        let operand = |text: &str| {
            let probe = book(
                &[
                    (1, 1, format!("=TYPE(({text})*1)")),
                    (5, 1, format!("=({text})*1")),
                ],
                false,
            );
            (probe[&(0, 1, 1)] == "number 3ff0000000000000")
                .then(|| number(&probe[&(0, 5, 1)]))
                .flatten()
        };
        let fire = match (operand(&l), operand(&r)) {
            (Some(a), Some(b)) => fires(a, op, b),
            _ => false,
        };
        if fire {
            fired += usize::from(raw[&(0, 1, 1)] != ZERO);
            assert_eq!(rewritten[&(0, 1, 1)], ZERO, "{formula} fires");
            assert_eq!(all, rewritten, "{formula} fires");
            let classes = |v: &Values| {
                v.keys()
                    .filter(|k| k.0 == DYNAMIC)
                    .copied()
                    .collect::<Vec<_>>()
            };
            assert_eq!(
                classes(&rewritten),
                classes(&raw),
                "{formula}: dynamic-array class changed"
            );
        } else {
            identity += 1;
            assert_eq!(rewritten, raw, "{formula} does not fire");
            assert_eq!(all, raw, "{formula}: the forced rewrite changes pristine");
        }
    }
    println!("cancellation corpus: {identity} rewritten and pristine, {fired} cancelled, {untouched} not rewritten");
    assert!(
        identity >= 1000,
        "only {identity} rewritten formulas where the rule cannot fire"
    );
    assert!(fired >= 20, "only {fired} cancelling formulas");
    assert!(
        untouched >= 200,
        "only {untouched} formulas without a final sum"
    );
}

#[test]
fn rewrite_keeps_pristine_stack_behaviour_on_chains_and_the_m2_stack_controls() {
    let chain: Vec<(i32, i32, String)> = (1..=140)
        .map(|r| (r, 1, format!("=A{}+B{}*0.03125", r + 1, (r % 9) + 1)))
        .chain([(141, 1, "3.125".to_owned())])
        .collect();
    assert_eq!(book(&chain, true), book(&chain, false));
    assert_eq!(forced(&chain), book(&chain, false));
    let three = [
        (1, 1, format!("={}A2+A3", "-".repeat(142))),
        (2, 1, "=A1".to_owned()),
        (3, 1, "=ISERROR(A1)".to_owned()),
    ];
    assert_eq!(book(&three, true), book(&three, false));
    let mut abs: Vec<(i32, i32, String)> = (1..55)
        .map(|r| (r, 1, format!("=ABS(IFERROR(A{},0))", r + 1)))
        .collect();
    abs.extend([
        (55, 1, "=A56+A57".into()),
        (56, 1, "=A55".into()),
        (57, 1, "=ISERROR(A55)".into()),
    ]);
    assert_eq!(book(&abs, true), book(&abs, false));
}

#[test]
fn rule_snaps_a_chain_of_cancellations_and_keeps_other_formulas_as_typed() {
    let chain = [
        (1, 1, "=0.5-0.4-0.1".to_owned()),
        (2, 1, "=A1*1E17+0.1+0.2-0.3".to_owned()),
        (3, 1, "=A2*1E17+1".to_owned()),
        (4, 1, "=A1+B3".to_owned()),
    ];
    let raw = book(&chain, false);
    let rule = book(&chain, true);
    assert_ne!(raw[&(0, 2, 1)], ZERO);
    assert_eq!(rule[&(0, 1, 1)], ZERO);
    assert_eq!(rule[&(0, 2, 1)], ZERO);
    assert_eq!(rule[&(0, 3, 1)], "number 3ff0000000000000");
    assert_eq!(rule[&(0, 4, 1)], raw[&(0, 3, 2)]);
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    let mut cancellation = Cancellation::default();
    for (row, col, input) in &chain {
        cancellation
            .set_input_with(&mut model, 0, *row, *col, input, false)
            .unwrap();
    }
    cancellation.evaluate(&mut model);
    assert_eq!(
        cancellation.snapped().collect::<Vec<_>>(),
        [(1, 1, 1), (1, 2, 1), (1, 4, 1)],
        "A4 (=A1+B3 with B3 blank) is +0 only once A1 is snapped"
    );
    assert_eq!(
        model.get_cell_formula(0, 3, 1).unwrap().as_deref(),
        Some("=A2*1e17+1")
    );
    cancellation
        .set_input_with(&mut model, 0, 1, 1, "=0.5-0.4", false)
        .unwrap();
    cancellation.evaluate(&mut model);
    assert_eq!(cancellation.snapped().count(), 0);
}

#[test]
fn rewrites_survive_a_second_evaluation_and_a_reload() {
    let chain = [
        (1, 1, "=0.5-0.4-0.1"),
        (2, 1, "=A1*1E17+0.1+0.2-0.3"),
        (3, 1, "=IMSECH(400)"),
        (4, 1, "=IMLN(0)"),
    ];
    let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
    let mut rule = Cancellation::default();
    for (row, col, input) in chain {
        rule.set_input_with(&mut model, 0, row, col, input, false)
            .unwrap();
    }
    rule.evaluate(&mut model);
    let first: Vec<_> = (1..=4).map(|r| value(&model, 0, r, 1)).collect();
    assert_eq!(first[..2], [ZERO, ZERO]);
    rule.set_input_with(&mut model, 0, 9, 9, "1", false).unwrap();
    rule.evaluate(&mut model);
    assert_eq!((1..=4).map(|r| value(&model, 0, r, 1)).collect::<Vec<_>>(), first);
    assert_eq!(rule.snapped().count(), 4);
    let mut reloaded = Model::from_workbook(model.workbook.clone(), "en").unwrap();
    reloaded.evaluate();
    assert_eq!(
        (1..=4).map(|r| value(&reloaded, 0, r, 1)).collect::<Vec<_>>(),
        first,
        "a rewrite pristine stringifies differently would change on reload"
    );
}
