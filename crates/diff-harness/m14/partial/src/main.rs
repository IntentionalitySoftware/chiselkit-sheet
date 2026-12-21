//! DAV-25 PR 4 gate leg (docs/contracts/m13.md section 11): run the fork's partial-pass entry,
//! `Model::evaluate_partial`, in the build it is compiled for and check it against a full
//! evaluation. Nothing in the engine calls it until PR 5, so without this leg no CI job runs it.
//!
//! Every case builds a workbook, evaluates it, edits it, runs a partial pass over the formulas the
//! edit makes dirty, and compares every listed cell with a fresh workbook holding the edited inputs
//! after a full `evaluate()`. The deep cases recurse past the depth limit inside the partial pass,
//! so its unwind and replay run; the LAMBDA case recurses at Excel's limit inside it. Two witness
//! cases give the partial pass a root that reads a stale formula and a stale spill cell, so the
//! clean-read check decides the answer: the tier build reads them as stored, the zero-tier build
//! (where the check is compiled out) evaluates the formula on demand and restarts on the spill.

use engine_base::expressions::types::CellReferenceIndex;
use engine_base::Model;

// Native debug code overflows 8 MiB on the LAMBDA case at Excel's limit, in a full evaluate() on main
// too (c73ff5f: n = 300 answers, n = 320 overflows); M9 owns stack headroom, this leg owns equality.
const STACK: usize = if cfg!(debug_assertions) { 64 } else { 8 } * 1024 * 1024;
const TIER: bool = cfg!(feature = "tier");

type Inputs = Vec<(i32, i32, String)>;

fn cell(name: &str) -> (i32, i32) {
    let split = name.find(|c: char| c.is_ascii_digit()).unwrap_or(name.len());
    let (letters, digits) = name.split_at(split);
    let column = letters.bytes().fold(0, |n, b| n * 26 + i32::from(b - b'A' + 1));
    (digits.parse().unwrap_or(0), column)
}

fn at(name: &str) -> CellReferenceIndex {
    let (row, column) = cell(name);
    CellReferenceIndex { sheet: 0, row, column }
}

fn model<'a>(inputs: &Inputs) -> Result<Model<'a>, String> {
    let mut model = Model::new_empty("m14", "en", "UTC", "en")?;
    for (row, column, value) in inputs {
        model.set_user_input(0, *row, *column, value.clone())?;
    }
    Ok(model)
}

fn texts(model: &Model, cells: &[String]) -> Result<Vec<String>, String> {
    cells
        .iter()
        .map(|c| {
            let (row, column) = cell(c);
            model.get_formatted_cell_value(0, row, column)
        })
        .collect()
}

fn set(inputs: &mut Inputs, name: &str, value: &str) {
    let (row, column) = cell(name);
    inputs.retain(|(r, c, _)| (*r, *c) != (row, column));
    inputs.push((row, column, value.to_string()));
}

/// What a case expects of the partial pass.
enum Expect {
    /// `Ok`, and every listed cell equals a full evaluation of the edited inputs.
    Full,
    /// `Ok`, and the listed cells read these texts (a root that read a stale cell as stored).
    Texts(Vec<&'static str>),
    /// The partial pass gives up for this reason.
    Fallback(&'static str),
}

struct Case {
    name: &'static str,
    before: Inputs,
    edits: Vec<(&'static str, String)>,
    roots: Vec<String>,
    cells: Vec<String>,
    depth: Option<usize>,
    expect: Expect,
}

fn run(case: &Case) -> Result<String, String> {
    let mut live = model(&case.before)?;
    if let Some(depth) = case.depth {
        live.set_max_evaluation_depth(depth);
    }
    live.evaluate();
    let mut after = case.before.clone();
    for (name, value) in &case.edits {
        let (row, column) = cell(name);
        live.set_user_input(0, row, column, value.clone())?;
        set(&mut after, name, value);
    }
    let roots: Vec<CellReferenceIndex> = case.roots.iter().map(|r| at(r)).collect();
    let outcome = live.evaluate_partial(&roots).map_err(|e| e.as_str());
    let got = texts(&live, &case.cells)?;
    let mut reference = model(&after)?;
    reference.evaluate();
    let full = texts(&reference, &case.cells)?;
    match (&case.expect, outcome) {
        (Expect::Full, Ok(())) if got == full => {}
        (Expect::Texts(want), Ok(())) if got == *want => {}
        (Expect::Fallback(want), Err(reason)) if reason == *want => {}
        (_, outcome) => {
            let first = (0..got.len()).find(|&i| got[i] != full[i]).unwrap_or(0);
            return Err(format!(
                "partial pass {outcome:?}; first difference {} = {:?}, full evaluation {:?}",
                case.cells[first], got[first], full[first]
            ));
        }
    }
    // From whatever the partial pass left, a full evaluation must still give the full answer.
    live.evaluate();
    let healed = texts(&live, &case.cells)?;
    if let Some(i) = (0..healed.len()).find(|&i| healed[i] != full[i]) {
        return Err(format!(
            "full evaluation after the partial pass: {} = {:?}, expected {:?}",
            case.cells[i], healed[i], full[i]
        ));
    }
    Ok(format!("{} roots, {} cells", roots.len(), case.cells.len()))
}

fn chain(rows: i32) -> Inputs {
    let mut inputs = vec![(1, 1, "1".to_string())];
    inputs.extend((2..=rows).map(|r| (r, 1, format!("=A{}+1", r - 1))));
    inputs
}

fn column_a(rows: std::ops::RangeInclusive<i32>) -> Vec<String> {
    rows.map(|r| format!("A{r}")).collect()
}

fn cases() -> Vec<Case> {
    const LAMBDA: &str = "=LET(f,LAMBDA(f,n,IF(n=0,0,f(f,n-1)+1)),f(f,A1))";
    let mut anchored = chain(300);
    anchored.push((1, 3, "=SEQUENCE(3)*A300".to_string()));
    anchored.push((1, 4, "=SUM(C1#)".to_string()));
    let mut anchored_roots = vec!["C1".to_string()];
    anchored_roots.extend(column_a(2..=300).into_iter().rev());
    anchored_roots.push("D1".to_string());
    let mut anchored_cells = column_a(1..=300);
    anchored_cells.extend(["C1", "C2", "C3", "D1"].map(String::from));
    vec![
        Case {
            name: "deep-chain-reversed",
            before: chain(300),
            edits: vec![("A1", "7".into())],
            roots: column_a(2..=300).into_iter().rev().collect(),
            cells: column_a(1..=300),
            depth: None,
            expect: Expect::Full,
        },
        Case {
            name: "deep-chain-depth-4",
            before: chain(300),
            edits: vec![("A1", "7".into())],
            roots: column_a(2..=300).into_iter().rev().collect(),
            cells: column_a(1..=300),
            depth: Some(4),
            expect: Expect::Full,
        },
        Case {
            name: "deep-chain-clean-prefix",
            before: chain(300),
            edits: vec![("A150", "=A149+2".into())],
            roots: column_a(150..=300).into_iter().rev().collect(),
            cells: column_a(1..=300),
            depth: None,
            expect: Expect::Full,
        },
        Case {
            name: "deep-chain-through-anchor",
            before: anchored,
            edits: vec![("A1", "7".into())],
            roots: anchored_roots,
            cells: anchored_cells,
            depth: None,
            expect: Expect::Full,
        },
        Case {
            name: "lambda-at-limit",
            before: vec![(1, 1, "200".into()), (1, 2, LAMBDA.into())],
            edits: vec![("A1", "340".into())],
            roots: vec!["B1".into()],
            cells: vec!["A1".into(), "B1".into()],
            depth: None,
            expect: Expect::Full,
        },
        Case {
            name: "witness-clean-formula",
            before: vec![(1, 1, "1".into()), (1, 24, "=A1*10".into()), (1, 18, "=X1+1".into())],
            edits: vec![("A1", "2".into())],
            roots: vec!["R1".into()],
            cells: vec!["X1".into(), "R1".into()],
            depth: None,
            expect: if TIER { Expect::Texts(vec!["10", "11"]) } else { Expect::Texts(vec!["20", "21"]) },
        },
        Case {
            name: "witness-clean-spill",
            before: vec![(1, 1, "1".into()), (1, 4, "=SEQUENCE(3)*A1".into()), (1, 5, "=D2+0".into())],
            edits: vec![("A1", "2".into())],
            roots: vec!["E1".into()],
            cells: vec!["D2".into(), "E1".into()],
            depth: None,
            expect: if TIER { Expect::Texts(vec!["2", "2"]) } else { Expect::Fallback("restart") },
        },
    ]
}

fn main() {
    let build = if TIER { "tier3_full" } else { "zero-tier" };
    let failed = std::thread::Builder::new()
        .stack_size(STACK)
        .spawn(move || {
            let mut failed = 0;
            for case in cases() {
                match run(&case) {
                    Ok(note) => println!("ok   {build} {}: {note}", case.name),
                    Err(why) => {
                        failed += 1;
                        println!("FAIL {build} {}: {why}", case.name);
                    }
                }
            }
            failed
        })
        .expect("spawn")
        .join()
        .unwrap_or(1);
    if failed > 0 {
        println!("M14 partial pass FAIL ({build}): {failed} case(s)");
        std::process::exit(1);
    }
    println!("M14 partial pass OK ({build})");
}
