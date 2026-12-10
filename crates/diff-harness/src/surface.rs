use super::{Cell, Oracle, Value, Workbook};

#[derive(Debug)]
enum Call<'a> {
    Sheet(&'a str),
    Put(Cell, &'a str),
    Read(Cell),
    Eval,
}

impl Call<'_> {
    fn apply<W: Workbook>(&self, book: &mut W) -> Result<Option<Value>, ()> {
        match *self {
            Self::Sheet(s) => book.add_sheet(s).map(|_| None),
            Self::Put(p, s) => book.write(p, s).map(|_| None),
            Self::Read(p) => book.read(p).map(Some),
            Self::Eval => book.evaluate().map(|_| None),
        }
        .map_err(|_| ())
    }
}

pub fn check_surface<W: Workbook>() {
    use Call::*;
    let a = Cell::new(0, 1, 1);
    let b = Cell::new(0, 1, 2);
    let other = Cell::new(1, 1, 1);
    let edge = Cell::new(1, 1_048_576, 16_384);
    let long = "界".repeat(31);
    let too_long = "界".repeat(32);
    const DONE: Result<Option<Value>, ()> = Ok(None);
    const REJECTED: Result<Option<Value>, ()> = Err(());
    let value = |v| Ok(Some(v));
    let num = |v: f64| value(Value::Number(v.to_bits()));
    let text = |s: &str| value(Value::Text(s.into()));
    let mut steps = vec![
        (Read(a), value(Value::Blank)),
        (Read(other), REJECTED),
        (Put(other, "1"), REJECTED),
        (Sheet("Sheet1"), REJECTED),
        (Sheet("sHeEt1"), REJECTED),
        (Sheet(""), REJECTED),
        (Sheet(&too_long), REJECTED),
    ];
    for name in ["a[b", "a]b", "a/b", "a\\b", "a:b", "a*b", "a?b"] {
        steps.push((Sheet(name), REJECTED));
    }
    steps.extend([
        (Sheet("Q4 inputs"), DONE),
        (Sheet("q4 INPUTS"), REJECTED),
        (Sheet(&long), DONE),
        (Put(edge, "9"), DONE),
        (Read(edge), num(9.0)),
        (Put(a, "'#ERROR!"), DONE),
        (Read(a), text("#ERROR!")),
        (Put(a, "=1/0"), DONE),
        (Read(a), REJECTED),
        (Eval, DONE),
        (Read(a), value(Value::Error("#DIV/0!".into()))),
        (Put(a, "=1+'Q4 inputs'!XFD1048576"), DONE),
        (Read(a), REJECTED),
        (Put(b, "=CELL(\"filename\")"), DONE),
        (Put(other, "=CELL(\"filename\",Sheet1!B1)"), DONE),
        (
            Put(Cell::new(0, 2, 1), "=CELL(\"filename\",'Q4 inputs'!B1)"),
            DONE,
        ),
        (Eval, DONE),
        (Read(a), num(10.0)),
        (Read(b), text("[Book1.xlsx]Sheet1")),
        (Read(other), text("[Book1.xlsx]Sheet1")),
        (Read(Cell::new(0, 2, 1)), text("[Book1.xlsx]Q4 inputs")),
        (Put(edge, "19"), DONE),
        (Eval, DONE),
        (Read(a), num(20.0)),
    ]);
    for (row, col) in [
        (0, 1),
        (-1, 1),
        (1_048_577, 1),
        (1, 0),
        (1, -1),
        (1, 16_385),
        (i32::MIN, 1),
        (i32::MAX, 1),
        (1, i32::MIN),
        (1, i32::MAX),
    ] {
        let p = Cell::new(0, row, col);
        steps.extend([
            (Put(p, "11"), REJECTED),
            (Put(p, ""), REJECTED),
            (Read(p), value(Value::Blank)),
        ]);
    }
    steps.extend([
        (Read(Cell::new(u32::MAX, 1, 1)), REJECTED),
        (Read(edge), num(19.0)),
        (Read(a), num(20.0)),
    ]);

    let mut oracle = Oracle::empty().unwrap();
    let transcript: Vec<_> = steps
        .iter()
        .map(|(call, witness)| {
            let actual = call.apply(&mut oracle);
            assert_eq!(&actual, witness, "oracle {call:?}");
            actual
        })
        .collect();
    let mut fresh = Oracle::empty().unwrap();
    let fresh_reads = [Read(a), Read(other)].map(|call| call.apply(&mut fresh));
    assert_eq!(fresh_reads, [value(Value::Blank), REJECTED]);
    assert_eq!(Read(a).apply(&mut oracle), num(20.0));
    let mut book = W::empty().unwrap();
    for ((call, _), expected) in steps.iter().zip(transcript) {
        assert_eq!(call.apply(&mut book), expected, "candidate {call:?}");
    }
    let mut fresh = W::empty().unwrap();
    assert_eq!(
        [Read(a), Read(other)].map(|call| call.apply(&mut fresh)),
        fresh_reads
    );
    assert_eq!(Read(a).apply(&mut book), num(20.0));
}
