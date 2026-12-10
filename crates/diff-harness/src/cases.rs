use super::{Batch, Case, Cell, Value};
use proptest::{collection::vec, prelude::*};

type Position = (u32, i32, i32);

fn batch(edits: &[(Position, &str)], witnesses: &[(Position, Value)]) -> Batch {
    Batch {
        edits: edits
            .iter()
            .map(|&((s, r, c), input)| (Cell::new(s, r, c), input.into()))
            .collect(),
        witnesses: witnesses
            .iter()
            .map(|((s, r, c), v)| (Cell::new(*s, *r, *c), v.clone()))
            .collect(),
    }
}

fn number(n: f64) -> Value {
    Value::Number(n.to_bits())
}

fn error(s: &str) -> Value {
    Value::Error(s.into())
}

fn text(s: &str) -> Value {
    Value::Text(s.into())
}

pub(super) fn spill_case() -> Case {
    Case {
        name: "spills",
        sheets: 2,
        rows: 4,
        columns: 4,
        batches: vec![
            batch(
                &[
                    ((0, 2, 2), "stop"),
                    ((0, 1, 1), "=SEQUENCE(2,2,10,3)"),
                    ((1, 1, 1), "=Sheet1!B2"),
                ],
                &[
                    ((0, 1, 1), error("#SPILL!")),
                    ((0, 1, 2), Value::Blank),
                    ((0, 2, 2), text("stop")),
                ],
            ),
            batch(
                &[((0, 2, 2), "")],
                &[
                    ((0, 1, 1), number(10.0)),
                    ((0, 1, 2), number(13.0)),
                    ((0, 2, 1), number(16.0)),
                    ((0, 2, 2), number(19.0)),
                    ((1, 1, 1), number(19.0)),
                ],
            ),
            batch(
                &[((0, 1, 1), "=SEQUENCE(3)")],
                &[
                    ((0, 3, 1), number(3.0)),
                    ((0, 1, 2), Value::Blank),
                    ((0, 2, 2), Value::Blank),
                ],
            ),
            batch(
                &[((0, 1, 1), "end")],
                &[
                    ((0, 1, 1), text("end")),
                    ((0, 2, 1), Value::Blank),
                    ((0, 3, 1), Value::Blank),
                ],
            ),
        ],
    }
}

fn types_case() -> Case {
    Case {
        name: "types and coercion",
        sheets: 2,
        rows: 5,
        columns: 5,
        batches: vec![
            batch(
                &[
                    ((0, 1, 2), "0"),
                    ((0, 1, 3), "=\"\""),
                    ((0, 1, 4), "'0"),
                    ((0, 1, 5), "FALSE"),
                    ((0, 2, 1), "=ISBLANK(A1)"),
                    ((0, 2, 2), "=ISBLANK(B1)"),
                    ((0, 2, 3), "=A1+B1"),
                    ((0, 2, 4), "=1/3"),
                    ((0, 2, 5), "'#DIV/0!"),
                    ((1, 1, 1), "=Sheet1!D2*2"),
                ],
                &[
                    ((0, 1, 1), Value::Blank),
                    ((0, 1, 2), number(0.0)),
                    ((0, 1, 3), text("")),
                    ((0, 1, 4), text("0")),
                    ((0, 1, 5), Value::Boolean(false)),
                    ((0, 2, 1), Value::Boolean(true)),
                    ((0, 2, 2), Value::Boolean(false)),
                    ((0, 2, 3), number(0.0)),
                    ((0, 2, 4), number(1.0 / 3.0)),
                    ((0, 2, 5), text("#DIV/0!")),
                    ((1, 1, 1), number(2.0 / 3.0)),
                ],
            ),
            batch(
                &[((0, 2, 4), "8"), ((0, 1, 2), ""), ((0, 1, 1), "0")],
                &[
                    ((0, 1, 1), number(0.0)),
                    ((0, 1, 2), Value::Blank),
                    ((0, 2, 1), Value::Boolean(false)),
                    ((0, 2, 2), Value::Boolean(true)),
                    ((1, 1, 1), number(16.0)),
                ],
            ),
        ],
    }
}

fn errors_case() -> Case {
    let codes = [
        "#NULL!", "#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#ERROR!", "#N/IMPL!",
        "#SPILL!", "#CALC!", "#CIRC!",
    ];
    let mut b = batch(
        &[
            ((0, 1, 1), "=1/0"),
            ((0, 2, 1), "=\"bad\"+1"),
            ((0, 3, 1), "=missing_name"),
            ((0, 4, 1), "=INDIRECT(\"A0\")"),
            ((0, 5, 1), "=Sheet2!A5+1"),
            ((1, 5, 1), "=Sheet1!A5+1"),
            ((1, 6, 1), "=Sheet1!A1+2"),
        ],
        &[
            ((0, 1, 1), error("#DIV/0!")),
            ((0, 2, 1), error("#VALUE!")),
            ((0, 3, 1), error("#NAME?")),
            ((0, 4, 1), error("#REF!")),
            ((0, 5, 1), error("#CIRC!")),
            ((1, 5, 1), error("#CIRC!")),
            ((1, 6, 1), error("#DIV/0!")),
        ],
    );
    for (i, code) in codes.into_iter().enumerate() {
        let p = Cell::new(0, i as i32 + 1, 3);
        b.edits.push((p, code.into()));
        b.witnesses.push((p, error(code)));
    }
    Case {
        name: "errors and recovery",
        sheets: 2,
        rows: 12,
        columns: 4,
        batches: vec![
            b,
            batch(
                &[((1, 5, 1), "9"), ((0, 1, 1), "=4")],
                &[((0, 5, 1), number(10.0)), ((1, 6, 1), number(6.0))],
            ),
        ],
    }
}

fn transpose_case() -> Case {
    Case {
        name: "typed cross-sheet transpose",
        sheets: 2,
        rows: 3,
        columns: 3,
        batches: vec![
            batch(
                &[
                    ((0, 1, 1), "'#DIV/0!"),
                    ((0, 1, 2), "=1/0"),
                    ((0, 2, 1), "FALSE"),
                    ((0, 2, 2), "=\"\""),
                    ((1, 2, 2), "=TRANSPOSE(Sheet1!A1:B2)"),
                ],
                &[
                    ((1, 2, 2), text("#DIV/0!")),
                    ((1, 3, 2), error("#DIV/0!")),
                    ((1, 2, 3), Value::Boolean(false)),
                    ((1, 3, 3), text("")),
                ],
            ),
            batch(
                &[((0, 1, 1), "=1/0"), ((0, 1, 2), "'#DIV/0!")],
                &[((1, 2, 2), error("#DIV/0!")), ((1, 3, 2), text("#DIV/0!"))],
            ),
        ],
    }
}

pub(super) fn fixed_cases() -> [Case; 4] {
    [types_case(), errors_case(), spill_case(), transpose_case()]
}

pub(super) fn spill_rewrites() -> impl Strategy<Value = Case> {
    (
        0u32..2,
        1i32..4,
        1i32..4,
        2i32..5,
        2i32..5,
        -30i32..30,
        -5i32..6,
        "[A-Z0-9=#'!?]{0,6}",
    )
        .prop_map(|(sheet, row, col, h, w, start, step, token)| {
            let peer = 1 - sheet;
            let anchor = (sheet, row, col);
            let child = (sheet, row + h - 1, col + w - 1);
            let observer = (peer, 1, 1);
            let blank = (peer, 2, 1);
            let addr = format!(
                "Sheet{}!{}{}",
                sheet + 1,
                char::from(b'A' + child.2 as u8 - 1),
                child.1
            );
            let seq = format!("=SEQUENCE({h},{w},{start},{step})");
            let last = number(f64::from(start + step * (h * w - 1)));
            Case {
                name: "rewrite a live spill child",
                sheets: 2,
                rows: child.1,
                columns: child.2,
                batches: vec![
                    batch(
                        &[
                            (anchor, &seq),
                            (observer, &format!("={addr}")),
                            (blank, &format!("=ISBLANK({addr})")),
                        ],
                        &[(child, last.clone()), (observer, last.clone())],
                    ),
                    batch(
                        &[(child, &format!("'{token}"))],
                        &[
                            (anchor, error("#SPILL!")),
                            (child, text(&token)),
                            (blank, Value::Boolean(false)),
                        ],
                    ),
                    batch(&[(child, "")], &[(observer, last.clone())]),
                    batch(
                        &[(anchor, "=SEQUENCE(1)")],
                        &[
                            (child, Value::Blank),
                            (blank, Value::Boolean(true)),
                            (observer, number(0.0)),
                        ],
                    ),
                    batch(
                        &[(child, &format!("=Sheet{}!A1", peer + 1))],
                        &[(child, error("#CIRC!")), (observer, error("#CIRC!"))],
                    ),
                    batch(&[(child, "=1/0")], &[(observer, error("#DIV/0!"))]),
                    batch(
                        &[(child, "0"), (child, ""), (anchor, &seq)],
                        &[(child, last.clone()), (observer, last)],
                    ),
                ],
            }
        })
}

#[derive(Debug, Clone)]
enum Input {
    Integer(i16),
    Fraction(i16, u8),
    Flag(bool),
    Text(String),
    Blank,
}

impl Input {
    fn source(self) -> String {
        match self {
            Self::Integer(n) => n.to_string(),
            Self::Fraction(n, d) => format!("={n}/{d}"),
            Self::Flag(b) => if b { "TRUE" } else { "FALSE" }.into(),
            Self::Text(s) => format!("'{s}"),
            Self::Blank => String::new(),
        }
    }
}

fn input() -> impl Strategy<Value = Input> {
    prop_oneof![
        5 => (-500i16..=500).prop_map(Input::Integer),
        3 => (-500i16..=500, 0u8..=13).prop_map(|(n,d)| Input::Fraction(n,d)),
        2 => any::<bool>().prop_map(Input::Flag),
        2 => "[A-Za-z0-9 #!?é]{0,8}".prop_map(Input::Text),
        1 => Just(Input::Blank),
    ]
}

type Edge = (u8, u8, u8);

fn edge() -> impl Strategy<Value = Edge> {
    (0u8..8, any::<u8>(), any::<u8>())
}

fn node(index: usize, sheets: u32) -> Cell {
    Cell::new(index as u32 % sheets, 1 + index as i32 / sheets as i32, 1)
}

fn formula(index: usize, sheets: u32, (op, a, b): Edge) -> String {
    let addr = |seed: u8| {
        let p = node(seed as usize % index, sheets);
        format!("Sheet{}!A{}", p.sheet + 1, p.row)
    };
    let (a, b) = (addr(a), addr(b));
    match op {
        0 => format!("={a}+{b}"),
        1 => format!("={a}-{b}"),
        2 => format!("={a}*{b}"),
        3 => format!("={a}/{b}"),
        4 => format!("=IF({a}>0,{a},{b})"),
        5 => format!("=SUM({a},{b})"),
        6 => format!("={a}={b}"),
        _ => format!("={a}&{b}"),
    }
}

pub(super) fn graphs() -> impl Strategy<Value = Case> {
    (2u32..=4, 3usize..=8)
        .prop_flat_map(|(sheets, levels)| {
            let width = sheets as usize;
            let size = width * levels;
            (
                Just(sheets),
                vec(input(), width),
                vec(edge(), size - width),
                vec(
                    (
                        0..width,
                        input(),
                        width..size,
                        edge(),
                        1i32..=3,
                        1i32..=3,
                        -19i16..=19,
                    ),
                    2..=6,
                ),
            )
        })
        .prop_map(|(sheets, roots, edges, changes)| {
            let width = sheets as usize;
            let size = roots.len() + edges.len();
            let mut initial = Batch::default();
            for (i, v) in roots.into_iter().enumerate() {
                initial.edits.push((node(i, sheets), v.source()));
            }
            for (k, edge) in edges.into_iter().enumerate() {
                let i = width + k;
                initial
                    .edits
                    .push((node(i, sheets), formula(i, sheets, edge)));
            }
            // Each sheet also depends on the previous one in an explicit cross-sheet chain.
            for s in 0..sheets {
                let f = if s == 0 {
                    "=A1".to_owned()
                } else {
                    format!("=SUM(Sheet{s}!B1,A1)")
                };
                initial.edits.push((Cell::new(s, 1, 2), f));
                let peer = 1 + (s + 1) % sheets;
                initial.edits.push((
                    Cell::new(s, 1, 3),
                    format!("=SUM(Sheet{peer}!A1:A{end})", end = size / width),
                ));
            }
            let anchor = Cell::new(0, 1, 4);
            let blocker = Cell::new(0, 2, 4);
            let cycle_end = Cell::new(sheets - 1, 1, 10);
            initial.edits.extend([
                (blocker, "occupied".into()),
                (anchor, "=SEQUENCE(2,2)".into()),
                (Cell::new(0, 1, 8), "=ISBLANK(I1)".into()),
                (Cell::new(0, 2, 8), "=1/I1".into()),
                (Cell::new(0, 1, 10), format!("=Sheet{sheets}!J1+1")),
                (cycle_end, "=Sheet1!J1+1".into()),
            ]);
            initial.witnesses.extend([
                (anchor, error("#SPILL!")),
                (Cell::new(0, 1, 8), Value::Boolean(true)),
                (Cell::new(0, 2, 8), error("#DIV/0!")),
                (cycle_end, error("#CIRC!")),
            ]);
            let mut batches = vec![initial];
            for (i, (leaf, v, ix, new_edge, h, w, start)) in changes.into_iter().enumerate() {
                let mut edits = Vec::new();
                if i == 0 {
                    edits.push((blocker, String::new()));
                    edits.push((cycle_end, format!("=Sheet{}!C1", leaf + 1)));
                }
                let clear = i % 2 == 1;
                edits.extend([
                    (node(leaf, sheets), v.source()),
                    (node(ix, sheets), formula(ix, sheets, new_edge)),
                    (Cell::new(0, 1, 9), if clear { "" } else { "0" }.into()),
                    (anchor, format!("=SEQUENCE({h},{w},{start})")),
                ]);
                batches.push(Batch {
                    edits,
                    witnesses: vec![
                        (
                            Cell::new(0, h, 3 + w),
                            number(f64::from(start) + f64::from(h * w - 1)),
                        ),
                        (Cell::new(0, 1, 8), Value::Boolean(clear)),
                    ],
                });
            }
            Case {
                name: "generated graph",
                sheets,
                rows: (size / width) as i32 + 1,
                columns: 11,
                batches,
            }
        })
}
