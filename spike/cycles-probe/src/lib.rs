//! Spike probe: evaluates a fixed corpus of cyclic workbooks and prints one
//! line per case with every cell's value, so that native debug, native
//! release and wasm32 outputs can be compared byte for byte.

use engine_core::{CellValue, Workbook};

#[cfg(target_arch = "wasm32")]
use wasm_bindgen::prelude::*;

pub struct Case {
    pub name: String,
    pub sheets: Vec<&'static str>,
    pub cells: Vec<(u32, i32, i32, String)>,
}

fn col(c: i32) -> String {
    let mut c = c;
    let mut s = String::new();
    while c > 0 {
        let r = (c - 1) % 26;
        s.insert(0, (b'A' + r as u8) as char);
        c = (c - 1) / 26;
    }
    s
}

fn a1(sheets: &[&str], from: u32, sheet: u32, row: i32, column: i32) -> String {
    if sheet == from {
        format!("{}{}", col(column), row)
    } else {
        format!("{}!{}{}", sheets[sheet as usize], col(column), row)
    }
}

struct Rng(u64);
impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
    fn below(&mut self, n: u64) -> u64 {
        self.next() % n
    }
}

fn one(name: String, cells: Vec<(i32, i32, String)>) -> Case {
    Case {
        name,
        sheets: vec!["Sheet1"],
        cells: cells.into_iter().map(|(r, c, s)| (0, r, c, s)).collect(),
    }
}

pub fn corpus() -> Vec<Case> {
    let mut cases = Vec::new();
    // Fixed shapes (CHIS-13 and the LibreOffice comparison set).
    let fixed: Vec<(&str, Vec<(i32, i32, &str)>)> = vec![
        ("self-loop", vec![(1, 1, "=A1+1"), (1, 2, "=ISERROR(A1)"), (1, 3, "=IFERROR(A1,7)")]),
        ("two-cycle", vec![(1, 1, "=B1+1"), (1, 2, "=A1+1"), (1, 3, "=A1*2"), (1, 4, "=ISERROR(B1)")]),
        ("three-cell", vec![(1, 1, "=-(A2+A3)"), (2, 1, "=A1"), (3, 1, "=ISERROR(A1)")]),
        ("if-false-self", vec![(1, 1, "=IF(FALSE,A1,5)"), (1, 2, "=IF(TRUE,7,B1)")]),
        ("if-switch-off", vec![(1, 1, "=IF(D1,A1,3)"), (1, 4, "FALSE")]),
        ("if-switch-on", vec![(1, 1, "=IF(D1,A1,3)"), (1, 4, "TRUE")]),
        ("ref-only", vec![(1, 1, "=ROW(A1)"), (1, 2, "=COLUMN(B1)"), (1, 3, "=ROWS(C1:C5)"), (1, 4, "=ISREF(D1)"), (1, 5, "=ISFORMULA(E1)"), (1, 6, "=OFFSET(F1,0,1)"), (1, 7, "4")]),
        ("range-self", vec![(1, 1, "1"), (2, 1, "1"), (10, 1, "=SUM(A1:A20)"), (5, 2, "=SUM(B:B)")]),
        ("indirect-cycle", vec![(1, 1, "=INDIRECT(\"B1\")"), (1, 2, "=A1+1"), (1, 3, "=ISERROR(A1)")]),
        ("iferror-in-cycle", vec![(1, 1, "=IFERROR(B1,0)+1"), (1, 2, "=A1")]),
        ("downstream", vec![(1, 1, "=B1"), (1, 2, "=A1"), (1, 3, "=A1+1"), (1, 4, "=C1+1")]),
        ("choose-lazy", vec![(1, 1, "=CHOOSE(1,5,A1)")]),
        ("C-reader-in-scc", vec![(1, 1, "=B1+C1"), (1, 2, "=A1"), (1, 3, "=ISERROR(B1)")]),
        ("breaker-off", vec![(1, 2, "0"), (2, 2, "100"), (3, 2, "=IF($B$1=1,(B2+B4)/2*0.05,0)"), (4, 2, "=B2+B3")]),
        ("breaker-on", vec![(1, 2, "1"), (2, 2, "100"), (3, 2, "=IF($B$1=1,(B2+B4)/2*0.05,0)"), (4, 2, "=B2+B3")]),
        ("guard-levels-live", vec![(1, 3, "=IF(E1>0,C1,1)"), (1, 5, "=IF(D1,E1,2)"), (1, 4, "FALSE")]),
        ("guard-levels-dead", vec![(1, 3, "=IF(E1>0,C1,1)"), (1, 5, "=IF(D1,E1,-2)"), (1, 4, "FALSE")]),
        ("guard-in-scc", vec![(1, 1, "=IF(B1>0,B1,0)"), (1, 2, "=A1+1")]),
        ("guard-volatile", vec![(1, 1, "=IF(RAND()>2,A1,1)")]),
        ("guard-error", vec![(1, 1, "=IF(D1,A1,3)"), (1, 4, "=NA()")]),
        ("guard-choose", vec![(1, 1, "=CHOOSE(D1,5,A1)"), (1, 4, "1"), (1, 2, "=CHOOSE(D1+1,5,B1)")]),
        ("guard-range-cond", vec![(1, 1, "=SUM(IF(D1:D2,A1,1))"), (1, 4, "FALSE"), (2, 4, "FALSE")]),
        ("ref-only-2", vec![(1, 1, "=CELL(\"address\",A1)"), (2, 1, "=TYPE(A1:C30)"), (4, 7, "=SUM(B2:E5 C:C 3:4)"), (5, 2, "=SUM(A1:C1 B:B)"), (2, 3, "=ROWS(C1:C3 C1:C3)"), (3, 3, "=CELL(\"contents\",C3)")]),
        ("iferror-fallback-self", vec![(1, 1, "=IFERROR(B1,A1)"), (1, 2, "4"), (2, 1, "=IFERROR(B2,A2)"), (2, 2, "=NA()"), (3, 1, "=IFNA(B3,A3)"), (3, 2, "=1/0")]),
        ("index-lookup-self", vec![(1, 1, "5"), (3, 1, "=INDEX(A1:A3,1)"), (5, 1, "=INDEX(A:A,1)*2"), (1, 4, "k"), (1, 5, "7"), (5, 5, "=VLOOKUP(\"k\",D1:E9,2,FALSE)")]),
        ("spill-self-read", vec![(1, 3, "=SEQUENCE(C4)"), (2, 4, "=C2:C4"), (4, 3, "=D4*2")]),
        ("spill-hash", vec![(1, 1, "=SEQUENCE(3)"), (1, 2, "=SUM(A1#)"), (5, 1, "=B1+1")]),
        ("guard-cross-sheet", vec![(1, 1, "=IF(Sheet1!D1,A2,0)+1"), (2, 1, "=A1*2"), (1, 4, "FALSE"), (3, 1, "=A2+A1")]),
    ];
    for (name, cells) in fixed {
        cases.push(one(name.to_string(), cells.into_iter().map(|(r, c, s)| (r, c, s.to_string())).collect()));
    }
    // three-cell-cycle with n unary minus signs (CHIS-13 release repro is 142).
    for n in (0..=600).step_by(6) {
        let f = format!("={}(A2+A3)", "-".repeat(n));
        cases.push(one(format!("minus-{n}"), vec![(1, 1, f), (2, 1, "=A1".into()), (3, 1, "=ISERROR(A1)".into())]));
    }
    // abs-iferror-chain of length l before the three-cell cycle.
    for l in 0..=120 {
        let mut cells = Vec::new();
        for r in 1..=l {
            cells.push((r, 1, format!("=ABS(IFERROR(A{},0))", r + 1)));
        }
        let c = l + 1;
        cells.push((c, 1, format!("=A{}+A{}", c + 1, c + 2)));
        cells.push((c + 1, 1, format!("=A{c}")));
        cells.push((c + 2, 1, format!("=ISERROR(A{c})")));
        cases.push(one(format!("abs-chain-{l}"), cells));
    }
    // The same, closed only through INDIRECT: invisible to the static graph.
    for l in (0..=120).step_by(3) {
        let mut cells = Vec::new();
        for r in 1..=l {
            cells.push((r, 1, format!("=ABS(IFERROR(A{},0))", r + 1)));
        }
        let c = l + 1;
        cells.push((c, 1, format!("=INDIRECT(\"A{}\")+INDIRECT(\"A{}\")", c + 1, c + 2)));
        cells.push((c + 1, 1, format!("=A{c}")));
        cells.push((c + 2, 1, format!("=ISERROR(A{c})")));
        cases.push(one(format!("indirect-chain-{l}"), cells));
    }
    // Nested functions around the cycle entry.
    for n in (0..=200).step_by(4) {
        let f = format!("={}A2+A3{}", "SUM(".repeat(n), ")".repeat(n));
        cases.push(one(format!("nest-sum-{n}"), vec![(1, 1, f), (2, 1, "=A1".into()), (3, 1, "=ISERROR(A1)".into())]));
    }
    // Random graphs over three sheets.
    let sheets = vec!["Sheet1", "West", "East"];
    for seed in 0..400u64 {
        let mut rng = Rng(seed * 7919 + 1);
        let n = 6 + rng.below(30) as i32;
        let nodes: Vec<(u32, i32, i32)> = (0..n)
            .map(|i| (rng.below(3) as u32, 1 + i, 1 + rng.below(3) as i32))
            .collect();
        let mut cells = Vec::new();
        for (i, &(s, r, c)) in nodes.iter().enumerate() {
            let pick = |rng: &mut Rng| {
                let (ts, tr, tc) = nodes[rng.below(n as u64) as usize];
                a1(&sheets, s, ts, tr, tc)
            };
            let wrap = rng.below(4) as usize * 25;
            let kind = rng.below(10);
            let body = match kind {
                0 => format!("{}", rng.below(9)),
                1 => format!("ISERROR({})", pick(&mut rng)),
                2 => format!("IFERROR({},{})", pick(&mut rng), rng.below(5)),
                3 => format!("IF({}>0,{},{})", pick(&mut rng), pick(&mut rng), rng.below(5)),
                4 => format!("ABS(IFERROR({},0))", pick(&mut rng)),
                5 => format!("{}+{}", pick(&mut rng), pick(&mut rng)),
                6 => format!("IF(FALSE,{},1)", pick(&mut rng)),
                7 => format!("ISERROR({})+{}", pick(&mut rng), pick(&mut rng)),
                _ => format!("{}*2", pick(&mut rng)),
            };
            let f = if kind == 0 {
                body
            } else {
                format!("={}({})", "-".repeat(wrap), body)
            };
            let _ = i;
            cells.push((s, r, c, f));
        }
        cases.push(Case { name: format!("random-{seed}"), sheets: sheets.clone(), cells });
    }
    cases
}

fn show(v: &CellValue) -> String {
    match v {
        CellValue::Blank => "_".into(),
        CellValue::Number(n) => format!("{n}"),
        CellValue::Text(s) => format!("'{s}"),
        CellValue::Boolean(b) => format!("{b}"),
        CellValue::Error(e) => e.clone(),
    }
}

pub fn run_case(case: &Case) -> Result<String, String> {
    let mut book = Workbook::new()?;
    for name in case.sheets.iter().skip(1) {
        book.add_sheet(name)?;
    }
    for (s, r, c, input) in &case.cells {
        book.set_user_input(*s, *r, *c, input)?;
    }
    book.evaluate()?;
    let mut out = format!("{}", case.name);
    let mut cells: Vec<_> = case.cells.iter().map(|(s, r, c, _)| (*s, *r, *c)).collect();
    cells.sort();
    cells.dedup();
    for (s, r, c) in cells {
        out.push_str(&format!(" {}={}", a1(&case.sheets, 99, s, r, c), show(&book.cell_value(s, r, c)?)));
    }
    Ok(out)
}

#[cfg_attr(target_arch = "wasm32", wasm_bindgen)]
pub fn case_count() -> usize {
    corpus().len()
}

#[cfg_attr(target_arch = "wasm32", wasm_bindgen)]
pub fn run_one(index: usize) -> String {
    let case = &corpus()[index];
    match run_case(case) {
        Ok(line) => line,
        Err(e) => format!("{} ERROR {e}", case.name),
    }
}

#[cfg_attr(target_arch = "wasm32", wasm_bindgen)]
pub fn run_all() -> String {
    let mut lines = Vec::new();
    for case in corpus() {
        match run_case(&case) {
            Ok(line) => lines.push(line),
            Err(e) => lines.push(format!("{} ERROR {e}", case.name)),
        }
    }
    lines.join("\n")
}

/// Runs a case straight on the upstream model, with the recursion limits
/// given (`None`: the defaults), and prints formatted values.
#[cfg(not(target_arch = "wasm32"))]
pub fn run_case_model(case: &Case, limits: Option<(usize, usize)>) -> Result<String, String> {
    let mut model = engine_base::Model::new_empty("probe", "en", "UTC", "en")?;
    for name in case.sheets.iter().skip(1) {
        model.add_sheet(name)?;
    }
    if let Some((depth, stack)) = limits {
        model.set_max_evaluation_depth(depth);
        model.set_max_evaluation_stack(stack);
    }
    for (s, r, c, input) in &case.cells {
        model.set_user_input(*s, *r, *c, input.clone())?;
    }
    model.evaluate();
    let mut out = case.name.to_string();
    let mut cells: Vec<_> = case.cells.iter().map(|(s, r, c, _)| (*s, *r, *c)).collect();
    cells.sort();
    cells.dedup();
    for (s, r, c) in cells {
        out.push_str(&format!(" {}={}", a1(&case.sheets, 99, s, r, c), model.get_formatted_cell_value(s, r, c)?));
    }
    Ok(out)
}
