//! Property test of the M4 read-route invariant over random small workbooks.
//!
//! Each case builds a few sheets of random blocks (text, numbers, dates,
//! booleans and formulas, with blank gaps, adjacent and diagonal contact),
//! then titles, notes, captions and status lines above tables, groups with
//! no text, and formulas that read those cells every way a formula can:
//! directly, in a branch never taken, in a range, a whole column or row,
//! through a schema name, across sheets, through INDIRECT and OFFSET, and
//! through criteria functions over ranges of different shapes.
//! It describes the book through the public API and checks the catalogue
//! with a route checker that shares none of the engine's reasoning.
//!
//! The invariant: every authored non-empty cell is readable at its own
//! address, unless it is **inert** and one of the ruled shapes. The shapes
//! are exactly what the locked catalogues leave without a route: literal
//! text or a formula that is the only authored cell of its group of
//! touching cells (a title or note; an unlabelled result with the values
//! it spills); and a caption, which is literal text with no occupied cell
//! directly left or right of it, in rows directly above a `t` field row
//! and within its columns, each such row all captions and sparser than the
//! next.
//!
//! Inert is established twice, and neither way asks the engine what it
//! exempted or uses its formula graph. First the checker scans the authored
//! formula text and the schema names itself: a cell inside any reference,
//! range or name a formula spells is read. Then it runs the counterfactual
//! on a fresh workbook: it overwrites the cell with every literal and
//! criterion operand of the case's formulas (a criterion answers only to
//! its own value), with a number, with text, and clears it, and no other
//! cell may move. The counterfactual knows nothing of how a function reads
//! its ranges, so it also finds reads outside the formula text, such as a
//! criteria range read in the shape of the range its function walks. A cell that anything reads
//! therefore needs a route whatever its shape, so an exemption can no longer
//! hide a live input.
//!
//! Keys are unique, `t` and `k` never write, a `p` writes exactly its own
//! cell, and the catalogue fits 1,500 tokens.
//!
//! `CORPUS` keeps every seed that once found a hole. Set
//! `M4_COVERAGE_CASES` to run more random cases than the default.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde_json::Value;

use crate::{CellValue, Edit, Workbook};

/// Seeds that found holes while the invariant was built, for the base
/// generator (no overlay). At round four (`4225141`) 10,509 of 20,000
/// random cases left 28,244 authored text cells without a route at their
/// own address: all-text columns, text headers over text, and text beside
/// text.
const CORPUS: &[u64] = &[
    12593849953128273823,
    12817332590634726143,
    9005344526246438652,
    6658421255299950962,
    3678928727828379826,
    900533777216625196,
    13361518677196427306,
    8085985084370204187,
    10304545723296231329,
    10380016474574717034,
    160707501222014264,
    5175194756178243167,
];

/// Seeds of the reader generator that found a hole at round six
/// (`54f96a6`): in 6,493 of 20,036 cases a formula read 7,709 cells that had
/// no route, 6,158 found by the checker's scan of the formula text and 1,551
/// only by the counterfactual (INDIRECT and OFFSET targets, a formula whose
/// spilled values are read, a note blocking a spill). They cover a status
/// line above a table, a blocked spill, INDIRECT, OFFSET, range and computed
/// names, a read spill, a read lone formula, and read numbers with no text.
const READ_CORPUS: &[u64] = &[
    2520789538473440768,
    14409329555182313651,
    2777433195108271136,
    5473089708254357343,
    5946313096624047142,
    3364767668661870645,
    12539764692435159653,
    5499964892398899799,
    4830395295379248223,
    953604618831271506,
    17909439574738852134,
    4686776384682728581,
    // Round seven (`3592d14`): 2,083 of 20,041 cases had a cell that a
    // criteria function reads in the walked range's shape and that had no
    // route, every one found only by the counterfactual.
    13917105671847110609,
    6094235306669788960,
    17085912917153415332,
    2702474950017950630,
    6398282073572291538,
    // Round eight (`1300f53`): 222 of 20,041 cases had a cell that a named
    // function reads through INDIRECT when it is handed over as a callback,
    // bound by LET, reached through another name or called from another
    // named function, and that had no route; 127 of them found only by a
    // probe folded from constant text.
    9135362479775579826,
    15555924782051933516,
    7423699767007607098,
    11769255283996416947,
    947490857251321887,
    15826976547425322987,
];

const DEFAULT_CASES: u64 = 3000;
const LAST_ROW: i32 = 1_048_576;
const LAST_COLUMN: i32 = 16_384;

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
    fn range(&mut self, lo: i32, hi: i32) -> i32 {
        lo + self.below((hi - lo + 1) as u64) as i32
    }
    fn chance(&mut self, percent: u64) -> bool {
        self.below(100) < percent
    }
    fn pick<'a>(&mut self, items: &[&'a str]) -> &'a str {
        items[self.below(items.len() as u64) as usize]
    }
}

fn letters(mut col: i32) -> String {
    let mut out = Vec::new();
    while col > 0 {
        out.push(b'A' + ((col - 1) % 26) as u8);
        col = (col - 1) / 26;
    }
    out.reverse();
    String::from_utf8(out).unwrap()
}

const WORDS: &[&str] = &[
    "SKU",
    "BK-017",
    "Net",
    "Total",
    "Cash",
    "Q1",
    "Q2",
    "Region",
    "Alice",
    "n/a",
    "Account",
    "Hours worked",
    "Net @B4",
    "Cash / B",
    "Note: estimates",
    "Opening",
    "Closing",
    "M. Ortiz",
    "Service",
    "Site visit",
    "Status",
    "Open",
    "x",
    "Total hours",
    "Worker",
    "Rate",
];

#[derive(Clone, Copy)]
enum Style {
    Table,
    Panel,
    Column,
    Mixed,
}

type Addr = (u32, i32, i32);

struct Case {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    cells: BTreeMap<Addr, String>,
}

fn text(rng: &mut Rng) -> String {
    match rng.below(4) {
        0 => format!("{} {}", rng.pick(WORDS), rng.range(1, 99)),
        1 => format!("ID-{:03}", rng.range(0, 999)),
        _ => rng.pick(WORDS).to_string(),
    }
}

fn number(rng: &mut Rng) -> String {
    match rng.below(5) {
        0 => format!("{}.{:02}", rng.range(0, 999), rng.range(0, 99)),
        1 => format!("{}", 2020 + rng.range(0, 9)),
        2 => format!("-{}", rng.range(1, 50)),
        _ => format!("{}", rng.range(0, 500)),
    }
}

struct Context<'a> {
    sheet: &'a str,
    others: &'a [String],
    names: &'a [String],
}

fn formula(rng: &mut Rng, cx: &Context, at: (i32, i32)) -> String {
    let cell = |rng: &mut Rng| format!("{}{}", letters(rng.range(1, 9)), rng.range(1, 16));
    match rng.below(13) {
        0 => format!("={}+1", cell(rng)),
        1 => {
            let c = letters(rng.range(1, 9));
            format!("=SUM({c}{}:{c}{})", rng.range(1, 6), rng.range(7, 16))
        }
        2 => "=2026+1".into(),
        3 => "=YEAR(TODAY())".into(),
        4 => format!("=\"FY \"&{}", 2020 + rng.range(0, 9)),
        5 => match cx.names.first() {
            Some(name) => format!("={name}*2"),
            None => format!("={}*3", cell(rng)),
        },
        6 => match cx.others.first() {
            Some(other) => format!("={other}!{}", cell(rng)),
            None => format!("={}!$B$2", cx.sheet),
        },
        7 => format!("=SEQUENCE({})", rng.range(1, 3)),
        8 => "=1/0".into(),
        9 => format!("={}{}*2", letters(at.1), at.0 + 1),
        10 => format!("={}{}+1", letters((at.1 - 1).max(1)), at.0),
        11 => format!("=IF({}>2,\"high\",\"low\")", cell(rng)),
        _ => format!("={}*{}", cell(rng), cell(rng)),
    }
}

fn value(rng: &mut Rng, cx: &Context, at: (i32, i32)) -> String {
    match rng.below(10) {
        0..=2 => text(rng),
        3..=5 => number(rng),
        6 => format!("2024-{:02}-{:02}", rng.range(1, 12), rng.range(1, 28)),
        7 => rng.pick(&["TRUE", "FALSE"]).to_string(),
        _ => formula(rng, cx, at),
    }
}

/// The base books: random blocks of four styles on one to three sheets.
fn generate(seed: u64) -> Case {
    let mut rng = Rng(seed);
    let count = rng.range(1, 3) as usize;
    let mut sheets = vec![(1, "Sheet1".to_string())];
    while sheets.len() < count {
        let id = rng.range(2, 900) as u32;
        if sheets.iter().all(|s| s.0 != id) {
            sheets.push((id, format!("S{id}")));
        }
    }
    let mut cells = BTreeMap::new();
    let mut names = Vec::new();
    if rng.chance(40) {
        let (id, sheet) = &sheets[rng.below(count as u64) as usize];
        let (r, c) = (rng.range(1, 12), rng.range(1, 8));
        names.push(("Driver".to_string(), format!("{sheet}!${}${r}", letters(c))));
        cells.insert((*id, r, c), number(&mut rng));
    }
    let name_list: Vec<String> = names.iter().map(|(n, _)| n.clone()).collect();
    for (id, name) in &sheets {
        let others: Vec<String> = sheets
            .iter()
            .filter(|s| s.0 != *id)
            .map(|s| s.1.clone())
            .collect();
        let cx = Context {
            sheet: name,
            others: &others,
            names: &name_list,
        };
        for _ in 0..rng.range(1, 4) {
            let style = match rng.below(4) {
                0 => Style::Table,
                1 => Style::Panel,
                2 => Style::Column,
                _ => Style::Mixed,
            };
            let (top, left) = (rng.range(1, 14), rng.range(1, 8));
            let rows = rng.range(1, 5);
            let cols = if matches!(style, Style::Column) {
                1
            } else {
                rng.range(1, 4)
            };
            let blanks = rng.below(25);
            for dr in 0..rows {
                for dc in 0..cols {
                    let at = (top + dr, left + dc);
                    if rng.chance(blanks) {
                        continue;
                    }
                    let input = match style {
                        Style::Table | Style::Column if dr == 0 => text(&mut rng),
                        Style::Panel if dc == 0 => text(&mut rng),
                        _ => value(&mut rng, &cx, at),
                    };
                    cells.insert((*id, at.0, at.1), input);
                }
            }
        }
    }
    if rng.chance(20) && !cells.is_empty() {
        if let Some(&(s, r, c)) = cells.keys().nth(rng.below(cells.len() as u64) as usize) {
            let sheet = &sheets.iter().find(|x| x.0 == s).unwrap().1;
            names.push((
                "Block".to_string(),
                format!(
                    "{sheet}!${}${}:${}${}",
                    letters(c),
                    r,
                    letters(c + 1),
                    r + 1
                ),
            ));
        }
    }
    Case {
        sheets,
        names,
        cells,
    }
}

/// `generate(seed)` plus decoration-shaped cells and formulas that read
/// them: the shapes an exemption could swallow.
fn generate_read(seed: u64) -> Case {
    let mut case = generate(seed);
    let mut rng = Rng(seed ^ 0x6A09_E667_F3BC_C908);
    let mut targets: Vec<Addr> = Vec::new();
    let sheet =
        |rng: &mut Rng, case: &Case| case.sheets[rng.below(case.sheets.len() as u64) as usize].0;
    // Tables under a title, side-by-side titles, a status line or a stack.
    for _ in 0..rng.range(0, 2) {
        let s = sheet(&mut rng, &case);
        let (mut top, left) = (rng.range(1, 26), rng.range(1, 9));
        let width = rng.range(2, 4);
        let put = |case: &mut Case, targets: &mut Vec<Addr>, r: i32, dc: i32, input: String| {
            case.cells.insert((s, r, left + dc), input);
            targets.push((s, r, left + dc));
        };
        let style = rng.below(7);
        if style == 6 {
            put(&mut case, &mut targets, top, 0, text(&mut rng));
            top += 1;
        }
        match style {
            0 => put(&mut case, &mut targets, top, 0, text(&mut rng)),
            1 => {
                put(&mut case, &mut targets, top, 0, text(&mut rng));
                if width > 2 {
                    put(&mut case, &mut targets, top, 2, text(&mut rng));
                }
            }
            2 | 6 => {
                put(&mut case, &mut targets, top, 0, "Status".into());
                put(
                    &mut case,
                    &mut targets,
                    top,
                    1,
                    rng.pick(&["HOLD", "OPEN"]).into(),
                );
            }
            3 => {
                put(&mut case, &mut targets, top, 0, text(&mut rng));
                put(&mut case, &mut targets, top, 1, number(&mut rng));
            }
            4 => put(
                &mut case,
                &mut targets,
                top,
                rng.range(1, width - 1),
                text(&mut rng),
            ),
            _ => {
                for dc in 0..width - 1 {
                    put(&mut case, &mut targets, top, dc, text(&mut rng));
                }
            }
        }
        for dc in 0..width {
            case.cells.insert((s, top + 1, left + dc), text(&mut rng));
        }
        for dr in 2..rng.range(3, 5) {
            case.cells.insert((s, top + dr, left), text(&mut rng));
            for dc in 1..width {
                let input = if rng.chance(15) {
                    format!("={}{}*2", letters(left + dc - 1), top + dr)
                } else {
                    number(&mut rng)
                };
                case.cells.insert((s, top + dr, left + dc), input);
            }
        }
    }
    // Notes and lone values.
    for _ in 0..rng.range(0, 2) {
        let at = (sheet(&mut rng, &case), rng.range(1, 30), rng.range(1, 12));
        let input = match rng.below(5) {
            0 => number(&mut rng),
            1 => "=40+2".to_string(),
            2 => {
                // A reader of the value spilled below reads this formula.
                targets.push((at.0, at.1 + 1, at.2));
                "=SEQUENCE(2)".to_string()
            }
            _ => text(&mut rng),
        };
        case.cells.entry(at).or_insert(input);
        targets.push(at);
    }
    // A group with no text: numbers, sometimes under their own total.
    if rng.chance(30) {
        let (s, top, col) = (sheet(&mut rng, &case), rng.range(1, 28), rng.range(1, 12));
        let n = rng.range(1, 3);
        for dr in 0..n {
            case.cells
                .entry((s, top + dr, col))
                .or_insert(number(&mut rng));
            targets.push((s, top + dr, col));
        }
        if rng.chance(50) {
            let c = letters(col);
            case.cells
                .entry((s, top + n, col))
                .or_insert(format!("=SUM({c}{top}:{c}{})", top + n - 1));
            targets.push((s, top + n, col));
        }
    }
    // Formulas that read a decoration, or any cell.
    for i in 0..rng.range(0, 3) {
        let (ts, tr, tc) = if !targets.is_empty() && rng.chance(75) {
            targets[rng.below(targets.len() as u64) as usize]
        } else if !case.cells.is_empty() {
            *case
                .cells
                .keys()
                .nth(rng.below(case.cells.len() as u64) as usize)
                .unwrap()
        } else {
            continue;
        };
        let host = (0..8)
            .map(|_| {
                let s = if rng.chance(75) {
                    ts
                } else {
                    sheet(&mut rng, &case)
                };
                (s, rng.range(1, 32), rng.range(1, 12))
            })
            .find(|at| !case.cells.contains_key(at) && *at != (ts, tr, tc));
        let Some(host) = host else { continue };
        let name = |id: u32| case.sheets.iter().find(|x| x.0 == id).unwrap().1.clone();
        let tab = name(ts);
        let q = if host.0 != ts || rng.chance(20) {
            format!("{tab}!")
        } else {
            String::new()
        };
        let (col, dollar) = (letters(tc), rng.pick(&["", "$"]));
        let a1 = format!("{dollar}{col}{dollar}{tr}");
        let input = match rng.below(15) {
            0 => format!("={q}{a1}"),
            1 => format!("=IF({q}{a1}=\"HOLD\",0,1)"),
            2 => format!("=IF(1=2,{q}{a1},0)"),
            3 => format!(
                "=SUM({q}{}{}:{}{})",
                letters((tc - 1).max(1)),
                (tr - 1).max(1),
                letters(tc + 1),
                tr + 1
            ),
            // Whole columns and rows (`B:B`, `1:1`) take IronCalc a quarter
            // of a second each to evaluate; the fixed regressions cover them.
            4 => format!("=COUNTA({q}{col}1:{col}60)"),
            5 => format!("=COUNTA({q}A{tr}:P{tr})"),
            6 => {
                case.names
                    .push((format!("Ctl{i}"), format!("{tab}!${col}${tr}")));
                format!("=Ctl{i}&\"\"")
            }
            7 => {
                case.names.push((
                    format!("Zone{i}"),
                    format!("{tab}!${col}${tr}:${}${}", letters(tc + 1), tr + 1),
                ));
                format!("=COUNTA(Zone{i})")
            }
            8 => {
                case.names
                    .push((format!("Calc{i}"), format!("{tab}!${col}${tr}&\"\"")));
                format!("=Calc{i}")
            }
            9 => format!("=INDIRECT(\"{tab}!{col}{tr}\")"),
            10 => format!("=INDIRECT(\"{tab}!{col}\"&{tr})"),
            11 => format!("=OFFSET({q}{col}{},-1,0)", tr + 1),
            12 => format!("=INDEX({q}{col}{tr}:{}{},1,1)", letters(tc + 1), tr + 1),
            13 => format!("=LET(x,{q}{a1},x)"),
            _ => format!("=IF({q}{a1}=\"\",1,2)"),
        };
        case.cells.insert(host, input);
    }
    // Criteria functions over ranges of different shapes. IronCalc walks
    // one range and reads the others at the same offsets from their own top
    // left corners, so a criteria range smaller than the walked one reads
    // cells its text does not span: here, the decoration. Some ranges are
    // computed (OFFSET, INDIRECT) and some calls go through a named
    // function; those choices draw from their own stream.
    let mut more = Rng(seed ^ 0x3C6E_F372_FE94_F82B);
    for i in 0..rng.range(0, 2) {
        let (ts, tr, tc) = if !targets.is_empty() && rng.chance(80) {
            targets[rng.below(targets.len() as u64) as usize]
        } else if !case.cells.is_empty() {
            *case
                .cells
                .keys()
                .nth(rng.below(case.cells.len() as u64) as usize)
                .unwrap()
        } else {
            continue;
        };
        let (h, w) = [(2, 1), (3, 1), (4, 1), (1, 2), (1, 3), (2, 2)][rng.below(6) as usize];
        // The decoration's offset in the walked shape, not its first cell.
        let (dr, dc) = loop {
            let at = (rng.range(0, h - 1), rng.range(0, w - 1));
            if at != (0, 0) {
                break at;
            }
        };
        let (ar, ac) = (tr - dr, tc - dc);
        if ar < 1 || ac < 1 {
            continue;
        }
        // The walked range: numbers wherever its cells are free.
        let ws = if rng.chance(70) {
            ts
        } else {
            sheet(&mut rng, &case)
        };
        let (wr, wc) = (rng.range(1, 28), rng.range(1, 10));
        let walked: Vec<Addr> = (0..h)
            .flat_map(|r| (0..w).map(move |c| (ws, wr + r, wc + c)))
            .collect();
        let host = (0..8)
            .map(|_| (ts, rng.range(1, 32), rng.range(1, 12)))
            .find(|at| !case.cells.contains_key(at) && *at != (ts, ar, ac) && !walked.contains(at));
        let Some(host) = host else { continue };
        if walked.contains(&(ts, tr, tc)) || walked.contains(&(ts, ar, ac)) {
            continue;
        }
        for at in &walked {
            let n = rng.range(1, 9).to_string();
            case.cells.entry(*at).or_insert(n);
        }
        let name = |id: u32| case.sheets.iter().find(|x| x.0 == id).unwrap().1.clone();
        let q = |id: u32| {
            if id == host.0 {
                String::new()
            } else {
                format!("{}!", name(id))
            }
        };
        let (tab, on_walked, on_target) = (name(ts), q(ws), q(ts));
        let sum = format!(
            "{on_walked}{}{wr}:{}{}",
            letters(wc),
            letters(wc + w - 1),
            wr + h - 1
        );
        let anchor = format!("{}{ar}", letters(ac));
        let range = match rng.below(4) {
            0 => {
                case.names
                    .push((format!("Crit{i}"), format!("{tab}!${}${ar}", letters(ac))));
                format!("Crit{i}")
            }
            1 => format!("{on_target}{anchor}:{anchor}"),
            _ => format!("{on_target}{anchor}"),
        };
        let test = rng.pick(&[
            "\"SHIP\"", "\">5\"", "\"<>\"", "\"HOLD\"", "7", "\"S*\"", "\"<>x\"",
        ]);
        let plain = !range.starts_with("Crit");
        let (sum, range) = match more.below(8) {
            0 if plain => (sum, format!("OFFSET({range},0,0)")),
            1 if plain => (sum, format!("INDIRECT(\"{tab}!{anchor}\")")),
            2 => (format!("OFFSET({sum},0,0)"), range),
            3 => {
                case.names.push((
                    format!("Tally{i}"),
                    format!("LAMBDA(a,b,SUMIFS(a,b,{test}))"),
                ));
                case.cells.insert(host, format!("=Tally{i}({sum},{range})"));
                continue;
            }
            _ => (sum, range),
        };
        let input = match rng.below(8) {
            0 => format!("=SUMIFS({sum},{range},{test})"),
            1 => format!("=COUNTIFS({sum},\"<>~none~\",{range},{test})"),
            2 => format!("=SUMIF({range},{test},{sum})"),
            3 => format!("=AVERAGEIF({range},{test},{sum})"),
            4 => format!("=AVERAGEIFS({sum},{range},{test})"),
            5 => format!("=MAXIFS({sum},{range},{test})"),
            6 => format!("=MINIFS({sum},{range},{test})"),
            _ => format!("=SUMIFS({sum},{sum},\"<>~none~\",{range},{test})"),
        };
        case.cells.insert(host, input);
    }
    // Callbacks: a function that reads the decoration through INDIRECT and
    // compares it with a text that only exists once its constant operands
    // are folded, handed over by name (to MAP, REDUCE or MAKEARRAY, through
    // a LET binding, another name or another named function), inline, or
    // kept in a plain name. Drawn from its own stream.
    let mut call = Rng(seed ^ 0xA54F_F53A_5F1D_36F1);
    if call.chance(12) && !case.cells.is_empty() {
        let (ts, tr, tc) = if !targets.is_empty() && call.chance(80) {
            targets[call.below(targets.len() as u64) as usize]
        } else {
            *case
                .cells
                .keys()
                .nth(call.below(case.cells.len() as u64) as usize)
                .unwrap()
        };
        let host = (0..8)
            .map(|_| (ts, call.range(1, 32), call.range(1, 12)))
            .find(|at| !case.cells.contains_key(at) && *at != (ts, tr, tc));
        if let Some(host) = host {
            let tab = case.sheets.iter().find(|x| x.0 == ts).unwrap().1.clone();
            let (col, addr) = (letters(tc), format!("{tab}!{}{tr}", letters(tc)));
            let want = call.pick(&[
                "\"SH\"&\"IP\"",
                "\"S\"&\"HI\"&\"P\"",
                "UPPER(\"ship\")",
                "CONCAT(\"HO\",\"LD\")",
                "LEFT(\"OPENED\",4)",
                "\"SHIP\"",
            ]);
            let test = |read: &str| format!("IF({read}={want},7,0)");
            let gate = format!("LAMBDA(a,{})", test("INDIRECT(a)"));
            let mut name = |stem: &str, expression: String| {
                case.names.push((stem.to_string(), expression));
                stem.to_string()
            };
            let input = match call.below(9) {
                0 => format!("=MAP({{\"{addr}\"}},{})", name("GateFn", gate)),
                1 => format!("=LET(f,{},f(\"{addr}\"))", name("GateFn", gate)),
                2 => {
                    let step = format!("LAMBDA(acc,a,acc+{})", test("INDIRECT(a)"));
                    format!("=REDUCE(0,{{\"{addr}\"}},{})", name("StepFn", step))
                }
                3 => {
                    let gate = name("GateFn", gate);
                    format!("=MAP({{\"{addr}\"}},{})", name("ViaFn", gate))
                }
                4 => format!("=SUM(MAP({{\"{addr}\"}},{}))", name("GateFn", gate)),
                5 => format!("=MAP({{\"{addr}\"}},{gate})"),
                6 => {
                    let read = format!("INDIRECT(\"{tab}!{col}\"&(q+{}))", tr - 1);
                    let make = format!("LAMBDA(q,z,{})", test(&read));
                    format!("=MAKEARRAY(1,1,{})", name("MakeFn", make))
                }
                7 => {
                    let gate = name("GateFn", gate);
                    let outer = name("OuterFn", format!("LAMBDA(x,MAP(x,{gate}))"));
                    format!("={outer}(\"{addr}\")")
                }
                _ => {
                    let read = format!("INDIRECT(\"{addr}\")");
                    format!("={}", name("DynRead", test(&read)))
                }
            };
            case.cells.insert(host, input);
        }
    }
    case
}

/// Values worth writing into a cell to see whether a formula reads it: a
/// number, a text and (last) nothing, and before those the literals of the
/// case's own formulas and names and the authored values of the single
/// cells they spell, where a criterion may be kept. A criterion or
/// comparison only answers to its own value (`"SHIP"`, the 5 of `">5"`, with
/// its neighbours), so arbitrary probes alone would call a cell it tests
/// inert.
fn probes(case: &Case) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut push = |text: String| {
        if !text.is_empty() && !out.contains(&text) && out.len() < 32 {
            out.push(text);
        }
    };
    let number = |text: &str, push: &mut dyn FnMut(String)| {
        if let Ok(n) = text.parse::<f64>() {
            if n.is_finite() && n.abs() < 1e12 {
                push(format!("{}", n + 1.0));
                push(format!("{}", n - 1.0));
            }
        }
    };
    // A criterion: its operator, then its operand, then the operand
    // without wildcards, and the operand's neighbours when it is a number.
    let criterion = |literal: &str, push: &mut dyn FnMut(String)| {
        let operand = literal.trim_start_matches(['<', '>', '=']);
        let plain: String = operand.chars().filter(|c| !"*?~".contains(*c)).collect();
        push(literal.to_string());
        push(operand.to_string());
        push(plain.clone());
        number(&plain, push);
    };
    let formulas = || {
        case.cells
            .values()
            .filter(|input| input.starts_with('='))
            .chain(case.names.iter().map(|(_, expression)| expression))
    };
    // First what the constant sub-expressions come to (`"SH"&"IP"`,
    // `UPPER("ship")`): the text a comparison really tests.
    for text in formulas() {
        let mut constants = Vec::new();
        let chars: Vec<char> = text.trim_start_matches('=').chars().collect();
        constant_parts(case, &chars, 0, &mut constants);
        for folded in constants.iter().filter_map(|c| fold(c)) {
            criterion(&folded, &mut push);
        }
    }
    for text in formulas() {
        let chars: Vec<char> = text.chars().collect();
        let mut i = 0;
        while i < chars.len() {
            let start = i;
            if chars[i] == '"' {
                i += 1;
                while i < chars.len() && chars[i] != '"' {
                    i += 1;
                }
                let literal: String = chars[start + 1..i.min(chars.len())].iter().collect();
                i += 1;
                criterion(&literal, &mut push);
            } else if chars[i].is_ascii_alphanumeric() || chars[i] == '.' {
                while i < chars.len()
                    && (chars[i].is_ascii_alphanumeric() || "._$!:".contains(chars[i]))
                {
                    i += 1;
                }
                let word: String = chars[start..i].iter().collect();
                if word.parse::<f64>().is_ok() {
                    push(word.clone());
                    number(&word, &mut push);
                }
            } else {
                i += 1;
            }
        }
    }
    for &(s, r1, c1, r2, c2) in &Spelled::scan(case).rects {
        let held = case.cells.get(&(s, r1, c1)).filter(|x| !x.starts_with('='));
        if let (true, Some(input)) = ((r1, c1) == (r2, c2), held) {
            push(input.clone());
        }
    }
    for fixed in ["987654.25", "~probe~", "TRUE"] {
        if !out.iter().any(|x| x == fixed) {
            out.push(fixed.into());
        }
    }
    out.push(String::new());
    out
}

/// Functions whose answer depends on where or when they are evaluated, or
/// that read cells: an expression calling one is not a constant.
const NOT_CONSTANT: &[&str] = &[
    "RAND",
    "RANDBETWEEN",
    "RANDARRAY",
    "NOW",
    "TODAY",
    "INDIRECT",
    "OFFSET",
    "ROW",
    "COLUMN",
    "CELL",
    "INFO",
    "SHEET",
    "SHEETS",
    "LAMBDA",
    "LET",
];

/// The pieces of `text` at nesting depth 0, outside strings, between the
/// characters of `separators`.
fn split(text: &[char], separators: &str) -> Vec<Vec<char>> {
    let (mut parts, mut depth, mut quoted) = (vec![Vec::new()], 0, false);
    for &c in text {
        match c {
            '"' => quoted = !quoted,
            '(' | '{' if !quoted => depth += 1,
            ')' | '}' if !quoted => depth -= 1,
            _ => {}
        }
        if depth == 0 && !quoted && separators.contains(c) {
            parts.push(Vec::new());
        } else {
            parts.last_mut().unwrap().push(c);
        }
    }
    parts.retain(|p| p.iter().any(|c| !c.is_whitespace()));
    parts
}

/// Whether `text` is an expression of literals, operators and functions
/// only: no reference, no name, no variable, no array, no error.
fn is_constant(case: &Case, text: &[char]) -> bool {
    let mut i = 0;
    while i < text.len() {
        let c = text[i];
        if c == '"' {
            i += 1;
            while i < text.len() && text[i] != '"' {
                i += 1;
            }
        } else if c.is_ascii_digit() || c == '.' {
            while i + 1 < text.len() && (text[i + 1].is_ascii_alphanumeric() || text[i + 1] == '.')
            {
                i += 1;
            }
        } else if c.is_ascii_alphabetic() || c == '_' {
            let start = i;
            while i + 1 < text.len() && (text[i + 1].is_ascii_alphanumeric() || text[i + 1] == '_')
            {
                i += 1;
            }
            let word: String = text[start..=i].iter().collect();
            let called = text[i + 1..].iter().find(|c| !c.is_whitespace()) == Some(&'(');
            let named = case.names.iter().any(|n| n.0.eq_ignore_ascii_case(&word));
            let fixed = if called {
                !named && !NOT_CONSTANT.contains(&word.to_ascii_uppercase().as_str())
            } else {
                ["TRUE", "FALSE"].contains(&word.to_ascii_uppercase().as_str())
            };
            if !fixed {
                return false;
            }
        } else if !c.is_whitespace() && !"()+-*/^&=<>,%".contains(c) {
            return false;
        }
        i += 1;
    }
    true
}

/// The largest constant sub-expressions of a formula text that are more
/// than one literal, found by splitting at operators and argument lists.
/// Only the authored text is read.
fn constant_parts(case: &Case, text: &[char], depth: usize, out: &mut Vec<String>) {
    let trimmed: String = text.iter().collect::<String>().trim().to_string();
    let text: Vec<char> = trimmed.chars().collect();
    if text.is_empty() || depth > 16 {
        return;
    }
    if is_constant(case, &text) {
        let literal = trimmed.parse::<f64>().is_ok()
            || (text[0] == '"'
                && text.last() == Some(&'"')
                && text.iter().filter(|c| **c == '"').count() == 2);
        let word = text.iter().all(|c| c.is_ascii_alphabetic());
        if !literal && !word && !out.contains(&trimmed) {
            out.push(trimmed);
        }
        return;
    }
    for operators in ["=<>", "&", "+-", "*/", "^"] {
        let parts = split(&text, operators);
        if parts.len() > 1 {
            for part in parts {
                constant_parts(case, &part, depth + 1, out);
            }
            return;
        }
    }
    // A call or a parenthesis that is the whole expression: its arguments.
    let Some(open) = text.iter().position(|c| *c == '(') else {
        return;
    };
    let whole = text.last() == Some(&')') && {
        let (mut depth, mut quoted) = (0, false);
        text[open..text.len() - 1].iter().all(|c| {
            quoted ^= *c == '"';
            if !quoted {
                depth += i32::from(*c == '(') - i32::from(*c == ')');
            }
            depth > 0
        })
    };
    if whole {
        for part in split(&text[open + 1..text.len() - 1], ",") {
            constant_parts(case, &part, depth + 1, out);
        }
    }
}

thread_local! {
    static FOLDED: std::cell::RefCell<HashMap<String, Option<String>>> = Default::default();
}

/// What a constant expression comes to, evaluated alone in an empty
/// workbook: a text, a number or a boolean, as it would be typed.
fn fold(expression: &str) -> Option<String> {
    if let Some(known) = FOLDED.with(|f| f.borrow().get(expression).cloned()) {
        return known;
    }
    let value = (|| {
        let mut book = Workbook::with_schema(&[(1, "Sheet1".to_string())], &[]).ok()?;
        let op = Edit::Set {
            sheet_id: 1,
            row: 1,
            col: 1,
            input: format!("={expression}"),
        };
        book.apply_batch(vec![op], 1_700_000_000_000, 7).ok()?;
        match book.cell_value(0, 1, 1).ok()? {
            CellValue::Text(text) => Some(text),
            CellValue::Number(n) => Some(format!("{n}")),
            CellValue::Boolean(b) => Some(if b { "TRUE" } else { "FALSE" }.to_string()),
            _ => None,
        }
    })();
    FOLDED.with(|f| f.borrow_mut().insert(expression.to_string(), value.clone()));
    value
}

/// The checker's own reading of formula text: the rectangles
/// `(sheet_id, r1, c1, r2, c2)` that the formulas of a case and the schema
/// names they use spell. It lexes the authored strings and nothing else.
struct Spelled {
    rects: Vec<(u32, i32, i32, i32, i32)>,
}

impl Spelled {
    fn scan(case: &Case) -> Self {
        let mut out = Spelled { rects: Vec::new() };
        for (&(sheet, _, _), input) in &case.cells {
            if input.starts_with('=') {
                out.formula(case, sheet, input, 0);
            }
        }
        out
    }

    fn contains(&self, (s, r, c): Addr) -> bool {
        self.rects
            .iter()
            .any(|&(sheet, r1, c1, r2, c2)| sheet == s && r1 <= r && r <= r2 && c1 <= c && c <= c2)
    }

    fn formula(&mut self, case: &Case, sheet: u32, text: &str, depth: usize) {
        let chars: Vec<char> = text.chars().collect();
        let mut i = 0;
        while i < chars.len() {
            if chars[i] == '"' {
                i += 1;
                while i < chars.len() && chars[i] != '"' {
                    i += 1;
                }
                i += 1;
                continue;
            }
            let atom = |c: char| c.is_ascii_alphanumeric() || "_$.!:".contains(c);
            if !atom(chars[i]) {
                i += 1;
                continue;
            }
            let start = i;
            while i < chars.len() && atom(chars[i]) {
                i += 1;
            }
            let word: String = chars[start..i].iter().collect();
            if chars.get(i) != Some(&'(') {
                self.atom(case, sheet, &word, depth);
            }
        }
    }

    fn atom(&mut self, case: &Case, sheet: u32, word: &str, depth: usize) {
        let (sheet, rest) = match word.split_once('!') {
            Some((tab, rest)) => {
                let Some(found) = case.sheets.iter().find(|s| s.1.eq_ignore_ascii_case(tab)) else {
                    return;
                };
                (found.0, rest)
            }
            None => (sheet, word),
        };
        // One end of a reference: (row, column), either absent.
        let end = |part: &str| -> Option<(Option<i32>, Option<i32>)> {
            let part = part.strip_prefix('$').unwrap_or(part);
            let split = part
                .find(|c: char| !c.is_ascii_alphabetic())
                .unwrap_or(part.len());
            let (col, row) = part.split_at(split);
            let row = row.strip_prefix('$').unwrap_or(row);
            if col.len() > 3 || !row.chars().all(|c| c.is_ascii_digit()) {
                return None;
            }
            let col = (!col.is_empty()).then(|| {
                col.chars()
                    .fold(0, |n, c| n * 26 + (c.to_ascii_uppercase() as i32 - 64))
            });
            let row = match row {
                "" => None,
                digits => Some(digits.parse().ok()?),
            };
            Some((row, col))
        };
        let parts: Vec<&str> = rest.split(':').collect();
        let rect = match parts[..] {
            [one] => match end(one) {
                Some((Some(r), Some(c))) => Some((r, c, r, c)),
                _ => None,
            },
            [a, b] => match (end(a), end(b)) {
                (Some((Some(r1), Some(c1))), Some((Some(r2), Some(c2)))) => Some((r1, c1, r2, c2)),
                (Some((None, Some(c1))), Some((None, Some(c2)))) => Some((1, c1, LAST_ROW, c2)),
                (Some((Some(r1), None)), Some((Some(r2), None))) => Some((r1, 1, r2, LAST_COLUMN)),
                _ => None,
            },
            _ => None,
        };
        if let Some((r1, c1, r2, c2)) = rect {
            self.rects
                .push((sheet, r1.min(r2), c1.min(c2), r1.max(r2), c1.max(c2)));
        } else if depth < 4 && !word.contains('!') {
            let named = case.names.iter().find(|n| n.0.eq_ignore_ascii_case(word));
            if let Some((_, expression)) = named {
                self.formula(case, sheet, expression, depth + 1);
            }
        }
    }
}

fn load(case: &Case) -> Result<Workbook, String> {
    let mut book =
        Workbook::with_schema(&case.sheets, &case.names).map_err(|e| format!("schema: {e}"))?;
    let ops = case
        .cells
        .iter()
        .map(|(&(sheet_id, row, col), input)| Edit::Set {
            sheet_id,
            row,
            col,
            input: input.clone(),
        })
        .collect();
    book.apply_batch(ops, 1_700_000_000_000, 7)
        .map_err(|e| format!("load: {e}"))?;
    Ok(book)
}

fn values(book: &Workbook) -> BTreeMap<Addr, CellValue> {
    let tabs: HashMap<u32, u32> = book
        .sheet_catalog()
        .iter()
        .enumerate()
        .map(|(i, s)| (s.0, i as u32))
        .collect();
    book.cell_addresses()
        .into_iter()
        .filter_map(|(s, r, c)| match book.cell_value(tabs[&s], r, c) {
            Ok(CellValue::Blank) | Err(_) => None,
            Ok(value) => Some(((s, r, c), value)),
        })
        .collect()
}

/// The counterfactual: the first other cell that moves when `at` is
/// overwritten with each of [`probes`], ending with a clear, on a fresh
/// workbook. The values a formula at `at` spills are its own, not another
/// cell's.
fn moves(case: &Case, at: Addr) -> Option<String> {
    let mut book = load(case).ok()?;
    let before = values(&book);
    let own: BTreeSet<Addr> = before
        .keys()
        .filter(|key| !case.cells.contains_key(key))
        .filter(|key| {
            book.trace_cell(**key).is_ok_and(|proof| {
                proof
                    .nodes
                    .iter()
                    .any(|n| n.cell == **key && n.formula.is_none() && n.reads.as_ref() == [at])
            })
        })
        .copied()
        .collect();
    for input in probes(case) {
        let op = Edit::Set {
            sheet_id: at.0,
            row: at.1,
            col: at.2,
            input: input.clone(),
        };
        if let Err(e) = book.apply_batch(vec![op], 1_700_000_000_000, 7) {
            return Some(format!("the edit {input:?} was rejected: {e}"));
        }
        let after = values(&book);
        let moved = before
            .keys()
            .chain(after.keys())
            .filter(|key| **key != at && !own.contains(key))
            .find(|key| before.get(key) != after.get(key));
        if let Some(&(s, r, c)) = moved {
            return Some(format!(
                "setting it to {input:?} moves sheet {s} {}{r} from {:?} to {:?}",
                letters(c),
                before.get(&(s, r, c)),
                after.get(&(s, r, c))
            ));
        }
    }
    None
}

fn regions(occupied: &BTreeSet<(i32, i32)>) -> Vec<BTreeSet<(i32, i32)>> {
    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    for &start in occupied {
        if !seen.insert(start) {
            continue;
        }
        let mut region = BTreeSet::new();
        let mut stack = vec![start];
        while let Some((r, c)) = stack.pop() {
            region.insert((r, c));
            for n in [(r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)] {
                if occupied.contains(&n) && seen.insert(n) {
                    stack.push(n);
                }
            }
        }
        out.push(region);
    }
    out
}

type Scalars = HashMap<(u64, i64, i64), Vec<String>>;
type Cell = (i64, i64);

/// The `p`/`k` keys of a catalogue, unique per kind and sheet, by cell; and
/// a problem for every key that names more than one cell.
fn scalars(digest: &Value, problems: &mut Vec<String>) -> Scalars {
    let mut keys: BTreeMap<(&str, u64, String), Vec<Cell>> = BTreeMap::new();
    for kind in ["p", "k"] {
        for e in digest[kind].as_array().unwrap() {
            keys.entry((kind, e[1].as_u64().unwrap(), e[0].as_str().unwrap().into()))
                .or_default()
                .push((e[2].as_i64().unwrap(), e[3].as_i64().unwrap()));
        }
    }
    let mut out: Scalars = HashMap::new();
    for ((kind, s, key), at) in keys {
        if at.len() > 1 {
            problems.push(format!("{kind} key {key:?} on sheet {s} names {at:?}"));
        } else {
            out.entry((s, at[0].0, at[0].1)).or_default().push(key);
        }
    }
    out
}

/// Whether a `t` locates `(s, r, c)` under the authored input of its header
/// cell, which is unique in that table.
fn in_table(tables: &[Value], case: &Case, (s, r, c): Addr) -> bool {
    tables.iter().any(|t| {
        let n = |i: usize| t[i].as_i64().unwrap();
        let (h, left, last) = (n(1), n(2), n(3));
        let heads: Vec<&str> = t[4]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        let j = i64::from(c) - left;
        if t[0].as_u64() != Some(u64::from(s))
            || !(h..=last).contains(&i64::from(r))
            || !(0..heads.len() as i64).contains(&j)
        {
            return false;
        }
        let head = heads[j as usize];
        let authored = case.cells.get(&(s, h as i32, c)).map_or("", |x| x.as_str());
        heads.iter().filter(|x| **x == head).count() == 1 && head == authored
    })
}

/// What a run exercised, so that a generator that stops producing the
/// shapes under test fails instead of passing vacuously.
#[derive(Default)]
struct Tally {
    /// Unrouted cells accepted as inert decoration.
    exempt: u64,
    /// Routed cells in an exempt shape that a formula spells: without the
    /// read they would have needed no route.
    read: u64,
    /// Routed cells in an exempt shape that no formula spells and that the
    /// counterfactual finds live: reads beyond the formula text, through a
    /// dynamic reference, a spill, or a criteria range's implicit extent.
    unspelled: u64,
}

/// Every violation of the invariant in one case, as readable lines.
fn check(case: &Case, tally: &mut Tally) -> Vec<String> {
    let mut book = match load(case) {
        Ok(book) => book,
        Err(e) => return vec![format!("SKIP {e}")],
    };
    let wire = match book.describe_model(1500) {
        Ok(wire) => wire,
        Err(e) => return vec![format!("describe(1500) failed: {e}")],
    };
    let mut problems = Vec::new();
    if book.describe_model(1500).as_ref() != Ok(&wire) {
        problems.push("describe is not deterministic".into());
    }
    let digest: Value = serde_json::from_str(&wire).unwrap();
    let scalar = scalars(&digest, &mut problems);
    let tables = digest["t"].as_array().unwrap().clone();
    let schema: BTreeSet<&str> = case.names.iter().map(|(n, _)| n.as_str()).collect();
    let spelled = Spelled::scan(case);
    let addresses = book.cell_addresses();
    for (index, &(sheet_id, _)) in book.sheet_catalog().iter().enumerate() {
        let s = u64::from(sheet_id);
        let occupied: BTreeSet<(i32, i32)> = addresses
            .iter()
            .filter(|a| a.0 == sheet_id)
            .map(|a| (a.1, a.2))
            .collect();
        let raw = |(r, c): (i32, i32)| case.cells.get(&(sheet_id, r, c)).filter(|x| !x.is_empty());
        let literal_text = |at: (i32, i32)| {
            raw(at).is_some_and(|x| !x.starts_with('='))
                && matches!(
                    book.cell_value(index as u32, at.0, at.1),
                    Ok(CellValue::Text(_))
                )
        };
        for region in regions(&occupied) {
            let alone = region.iter().filter(|&&at| raw(at).is_some()).count() == 1;
            let row = |r: i32| region.range((r, i32::MIN)..=(r, i32::MAX));
            let captions = |(r, c): (i32, i32)| {
                literal_text((r, c))
                    && !occupied.contains(&(r, c - 1))
                    && !occupied.contains(&(r, c + 1))
            };
            let caption = |(r, c): (i32, i32)| {
                tables.iter().any(|t| {
                    let n = |i: usize| t[i].as_i64().unwrap() as i32;
                    let (h, left) = (n(1), n(2));
                    let right = left + t[4].as_array().unwrap().len() as i32 - 1;
                    t[0].as_u64() == Some(s)
                        && h > r
                        && (left..=right).contains(&c)
                        && row(h).next().is_some()
                        && (r..h).all(|k| {
                            row(k).all(|&at| captions(at)) && row(k).count() < row(k + 1).count()
                        })
                })
            };
            for &(r, c) in &region {
                let Some(input) = raw((r, c)) else { continue };
                let at_cell = scalar.contains_key(&(s, i64::from(r), i64::from(c)));
                let labels = literal_text((r, c))
                    && occupied
                        .range((r, c + 1)..=(r, i32::MAX))
                        .next()
                        .and_then(|&(rr, cc)| scalar.get(&(s, i64::from(rr), i64::from(cc))))
                        .is_some_and(|keys| {
                            keys.iter().any(|k| {
                                schema.contains(k.as_str())
                                    || k == input
                                    || k.starts_with(&format!("{input} / "))
                                    || k.starts_with(&format!("{input} @"))
                            })
                        });
                let routed = at_cell || labels || in_table(&tables, case, (sheet_id, r, c));
                let shape = if input.starts_with('=') {
                    alone
                } else {
                    literal_text((r, c)) && (alone || caption((r, c)))
                };
                let read = spelled.contains((sheet_id, r, c));
                let place = format!("{input:?} at sheet {sheet_id} {}{r}", letters(c));
                if routed {
                    tally.read += u64::from(shape && read);
                    if shape && !read && moves(case, (sheet_id, r, c)).is_some() {
                        tally.unspelled += 1;
                    }
                } else if !shape {
                    problems.push(format!("no read route for {place}"));
                } else if read {
                    problems.push(format!("a formula reads {place}, which has no read route"));
                } else if let Some(moved) = moves(case, (sheet_id, r, c)) {
                    problems.push(format!("{place} has no read route, but {moved}"));
                } else {
                    tally.exempt += 1;
                }
            }
        }
    }
    authority(&mut book, case, &digest, &mut problems);
    problems
}

/// `t` and `k` never write or consume a transaction; each `p` writes exactly
/// its own cell.
fn authority(book: &mut Workbook, case: &Case, digest: &Value, problems: &mut Vec<String>) {
    let inputs = |book: &Workbook| -> BTreeMap<Addr, Option<String>> {
        book.cell_addresses()
            .into_iter()
            .map(|(s, r, c)| ((s, r, c), book.cell_input(s, r, c).unwrap()))
            .collect()
    };
    let sheet_name = |s: u64| {
        case.sheets
            .iter()
            .find(|x| u64::from(x.0) == s)
            .unwrap()
            .1
            .clone()
    };
    let snapshot = inputs(book);
    for (i, t) in digest["t"].as_array().unwrap().iter().enumerate() {
        let op = serde_json::json!([["t", i, t[4][0], 0, "0"]]).to_string();
        match book.apply_semantic_patch(&op, 0, 1) {
            Err(e) if e.contains("UndeclaredExtent") => {}
            other => problems.push(format!("t write {op} returned {other:?}")),
        }
    }
    for e in digest["k"].as_array().unwrap() {
        let op = serde_json::json!([["k", sheet_name(e[1].as_u64().unwrap()), e[0], "0"]]);
        match book.apply_semantic_patch(&op.to_string(), 0, 1) {
            Err(e) if e.contains("UndeclaredExtent") => {}
            other => problems.push(format!("k write {op} returned {other:?}")),
        }
    }
    if inputs(book) != snapshot {
        problems.push("a rejected t/k patch changed an input".into());
    }
    match book.apply_semantic_patch("[]", 0, 1) {
        Ok(diff) if serde_json::from_str::<Value>(&diff).unwrap()["tx"] == 2 => {}
        other => problems.push(format!("empty patch after rejections: {other:?}")),
    }
    for e in digest["p"].as_array().unwrap() {
        let at = (
            e[1].as_u64().unwrap() as u32,
            e[2].as_i64().unwrap() as i32,
            e[3].as_i64().unwrap() as i32,
        );
        let mut expected = inputs(book);
        expected.insert(at, Some("4321".into()));
        let op = serde_json::json!([["p", sheet_name(u64::from(at.0)), e[0], "4321"]]);
        if let Err(err) = book.apply_semantic_patch(&op.to_string(), 0, 1) {
            problems.push(format!("p write {op} rejected: {err}"));
        } else if inputs(book) != expected {
            problems.push(format!("p write {op} did not write exactly its own cell"));
        }
    }
}

fn show(case: &Case) -> String {
    format!(
        "sheets={:?} names={:?} cells={:?}",
        case.sheets, case.names, case.cells
    )
}

#[test]
fn every_authored_field_has_a_read_route() {
    let cases = std::env::var("M4_COVERAGE_CASES")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(DEFAULT_CASES);
    let mut base = Rng(0x4D34_C0DE);
    // (seed, with readers)
    let books: Vec<(u64, bool)> = CORPUS
        .iter()
        .map(|&seed| (seed, false))
        .chain(CORPUS.iter().chain(READ_CORPUS).map(|&seed| (seed, true)))
        .chain((0..cases).map(|_| (base.next(), true)))
        .collect();
    let workers = std::thread::available_parallelism().map_or(1, |n| n.get());
    let run = |books: &[(u64, bool)]| {
        let mut tally = Tally::default();
        let mut failures = Vec::new();
        for &(seed, readers) in books {
            let case = if readers {
                generate_read(seed)
            } else {
                generate(seed)
            };
            let problems = check(&case, &mut tally);
            if !problems.is_empty() {
                let failure = format!("seed {seed}: {}\n  {}", problems.join("; "), show(&case));
                eprintln!("{failure}");
                failures.push(failure);
            }
        }
        (tally, failures)
    };
    let results: Vec<(Tally, Vec<String>)> = std::thread::scope(|scope| {
        let handles: Vec<_> = books
            .chunks(books.len().div_ceil(workers))
            .map(|chunk| scope.spawn(move || run(chunk)))
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    let mut tally = Tally::default();
    let mut failures = Vec::new();
    for (part, failed) in results {
        tally.exempt += part.exempt;
        tally.read += part.read;
        tally.unspelled += part.unspelled;
        failures.extend(failed);
    }
    assert!(
        failures.is_empty(),
        "{} of {} cases failed:\n{}",
        failures.len(),
        books.len(),
        failures[..failures.len().min(8)].join("\n")
    );
    eprintln!(
        "{} cases: {} inert cells without a route, {} read decorations with one, {} more live \
         beyond the formula text",
        books.len(),
        tally.exempt,
        tally.read,
        tally.unspelled
    );
    assert!(
        cases < 1000
            || (tally.exempt > cases / 20
                && tally.read > cases / 20
                && tally.unspelled > cases / 100),
        "the generator no longer exercises exemptions: {} exempt, {} read, {} unspelled in \
         {cases} cases",
        tally.exempt,
        tally.read,
        tally.unspelled
    );
}

fn book(cells: &[(u32, i32, i32, &str)], names: &[(&str, &str)]) -> Case {
    let mut sheets = vec![(1, "Sheet1".to_string())];
    for &(s, ..) in cells {
        if sheets.iter().all(|x| x.0 != s) {
            sheets.push((s, format!("S{s}")));
        }
    }
    Case {
        sheets,
        names: names
            .iter()
            .map(|(n, e)| (n.to_string(), e.to_string()))
            .collect(),
        cells: cells
            .iter()
            .map(|&(s, r, c, input)| ((s, r, c), input.to_string()))
            .collect(),
    }
}

fn digest(case: &Case) -> Value {
    serde_json::from_str(&load(case).unwrap().describe_model(1500).unwrap()).unwrap()
}

#[test]
fn round_five_text_column_is_a_table() {
    let case = book(&[(1, 4, 1, "SKU"), (1, 5, 1, "BK-017")], &[]);
    assert_eq!(
        digest(&case)["t"],
        serde_json::json!([[1, 4, 1, 5, ["SKU"]]])
    );
}

/// The dispatch sheet of round six, with and without the formula that
/// reads its status.
const DISPATCH: &[(u32, i32, i32, &str)] = &[
    (1, 1, 1, "Status"),
    (1, 1, 2, "HOLD"),
    (1, 2, 1, "Order ID"),
    (1, 2, 2, "Units"),
    (1, 2, 3, "To ship"),
    (1, 3, 1, "BK-017"),
    (1, 3, 2, "4"),
];

#[test]
fn round_six_a_status_line_above_a_table_is_a_parameter() {
    let mut cells = DISPATCH.to_vec();
    cells.push((1, 3, 3, "=IF(B1=\"HOLD\",0,B3)"));
    let case = book(&cells, &[]);
    let digest = digest(&case);
    assert_eq!(digest["p"][0], serde_json::json!(["Status", 1, 1, 2]));
    assert_eq!(
        digest["t"],
        serde_json::json!([[1, 2, 1, 3, ["Order ID", "Units", "To ship"]]])
    );
    assert_eq!(check(&case, &mut Tally::default()), Vec::<String>::new());
    let mut book = load(&case).unwrap();
    book.describe_model(1500).unwrap();
    let diff = book
        .apply_semantic_patch(r#"[["p","Sheet1","Status","OPEN"]]"#, 0, 1)
        .unwrap();
    let diff: Value = serde_json::from_str(&diff).unwrap();
    let moved = diff["k"][0].as_array().unwrap().len() as u64 + diff["other"][0].as_u64().unwrap();
    assert_eq!(moved, 1, "{diff}");
    assert_eq!(book.cell_value(0, 3, 3), Ok(CellValue::Number(4.0)));
}

/// Every way a formula can read a title, a note, a caption or an unlabelled
/// value gives that cell a route; the same book without the reader leaves
/// it without one, and the checker accepts both.
#[test]
fn round_six_no_read_cell_goes_without_a_route() {
    // (the decoration, its sheet's other cells, readers that must route it)
    let title: &[(u32, i32, i32, &str)] = &[
        (1, 1, 2, "Dispatch board"),
        (1, 2, 1, "Order ID"),
        (1, 2, 2, "Units"),
        (1, 2, 3, "To ship"),
        (1, 3, 1, "BK-017"),
        (1, 3, 2, "4"),
        (1, 3, 3, "9"),
    ];
    let note: &[(u32, i32, i32, &str)] = &[(1, 1, 2, "HOLD"), (1, 5, 5, "Qty"), (1, 6, 5, "3")];
    let lone_formula: &[(u32, i32, i32, &str)] =
        &[(1, 1, 2, "=40+2"), (1, 5, 5, "Qty"), (1, 6, 5, "3")];
    let readers: &[(&str, &[(&str, &str)])] = &[
        ("=B1", &[]),
        ("=$B$1&\"\"", &[]),
        ("=IF(1=2,B1,0)", &[]),
        ("=COUNTA(A1:C1)", &[]),
        ("=COUNTA(B:B)", &[]),
        ("=COUNTA(1:1)", &[]),
        ("=Sheet1!B1", &[]),
        ("=Ctl&\"\"", &[("Ctl", "Sheet1!$B$1")]),
        ("=COUNTA(Zone)", &[("Zone", "Sheet1!$A$1:$B$1")]),
        ("=Calc", &[("Calc", "Sheet1!$B$1&\"\"")]),
        ("=INDIRECT(\"B1\")", &[]),
        ("=INDIRECT(\"B\"&1)", &[]),
        ("=OFFSET(A1,0,1)", &[]),
        ("=OFFSET(B2,-1,0)", &[]),
        ("=INDEX(A1:C1,1,2)", &[]),
        ("=LET(x,B1,x)", &[]),
    ];
    let routed = |case: &Case| {
        let digest = digest(case);
        let scalar = ["p", "k"]
            .iter()
            .flat_map(|kind| digest[*kind].as_array().unwrap().clone())
            .any(|e| e[1] == 1 && e[2] == 1 && e[3] == 2);
        scalar || in_table(digest["t"].as_array().unwrap(), case, (1, 1, 2))
    };
    for (shape, cells) in [("title", title), ("note", note), ("formula", lone_formula)] {
        let quiet = book(cells, &[]);
        assert!(
            !routed(&quiet),
            "{shape}: an unread decoration gained a route"
        );
        assert_eq!(check(&quiet, &mut Tally::default()), Vec::<String>::new());
        for (reader, names) in readers {
            for host in [(1, 9, 9), (7, 2, 2)] {
                if host.0 != 1 && !reader.contains("Sheet1!") && names.is_empty() {
                    continue;
                }
                let mut cells = cells.to_vec();
                cells.push((host.0, host.1, host.2, reader));
                let case = book(&cells, names);
                assert!(
                    routed(&case),
                    "{shape} read by {reader} on sheet {}: no route",
                    host.0
                );
                assert_eq!(
                    check(&case, &mut Tally::default()),
                    Vec::<String>::new(),
                    "{shape} read by {reader}"
                );
            }
        }
    }
}

/// A cell in the way of a spill keeps it blocked, and a formula that reads
/// spilled values reads the formula that spills them.
#[test]
fn round_six_spills_read_what_blocks_and_feeds_them() {
    let routed = |case: &Case, at: Addr| in_table(digest(case)["t"].as_array().unwrap(), case, at);
    let blocked = book(&[(1, 1, 1, "=SEQUENCE(3)"), (1, 3, 1, "see ops")], &[]);
    assert_eq!(
        load(&blocked).unwrap().cell_value(0, 1, 1),
        Ok(CellValue::Error("#SPILL!".into()))
    );
    assert!(
        routed(&blocked, (1, 3, 1)),
        "a note blocking a spill has no route"
    );
    assert_eq!(check(&blocked, &mut Tally::default()), Vec::<String>::new());
    let fed = book(&[(1, 1, 1, "=SEQUENCE(3)"), (1, 9, 9, "=SUM(A2:A3)")], &[]);
    assert!(
        routed(&fed, (1, 1, 1)),
        "a formula whose spill is summed has no route"
    );
    assert_eq!(check(&fed, &mut Tally::default()), Vec::<String>::new());
    let free = book(&[(1, 1, 1, "=SEQUENCE(3)"), (1, 9, 9, "=SUM(C2:C3)")], &[]);
    assert!(!routed(&free, (1, 1, 1)));
    assert_eq!(check(&free, &mut Tally::default()), Vec::<String>::new());
}

/// The checker's own scan sees every spelling the generator writes.
#[test]
fn the_checker_reads_references_without_the_engine() {
    for (formula, names) in [
        ("=B1", vec![]),
        ("=$B$1+1", vec![]),
        ("=IF(1=2,b$1,\"A9\")", vec![]),
        ("=SUM(A1:C2)", vec![]),
        ("=COUNTA(B:B)", vec![]),
        ("=COUNTA($1:$1)", vec![]),
        ("=Sheet1!B1", vec![]),
        ("=sheet1!$A$1:$B$1", vec![]),
        ("=Ctl&\"\"", vec![("Ctl", "Sheet1!$B$1")]),
        ("=COUNTA(zone)", vec![("Zone", "Sheet1!$A$1:$B$2")]),
        ("=Calc", vec![("Calc", "Sheet1!$B$1&\"\"")]),
        ("=LET(x,B1,x)", vec![]),
        ("=INDEX(B1:C2,1,1)", vec![]),
    ] {
        let case = book(&[(1, 1, 2, "HOLD"), (7, 5, 5, formula)], &names);
        let case = Case {
            cells: [
                ((1, 1, 2), "HOLD".to_string()),
                ((1, 5, 5), formula.to_string()),
            ]
            .into(),
            ..case
        };
        assert!(Spelled::scan(&case).contains((1, 1, 2)), "{formula}");
        assert!(!Spelled::scan(&case).contains((1, 2, 4)), "{formula}");
        assert!(!Spelled::scan(&case).contains((7, 1, 2)), "{formula}");
    }
    let quiet = book(
        &[(1, 1, 2, "HOLD"), (1, 5, 5, "=\"B1\"&LOG10(100)+2026")],
        &[],
    );
    assert!(!Spelled::scan(&quiet).contains((1, 1, 2)));
}

/// Whatever spells the read, a cell whose edit moves another cell has a
/// route. This sweeps reader spellings the random generator does not write
/// (and the checker's scan need not understand) through the counterfactual
/// alone: lower case, quoted sheets, unions, intersections, relative names,
/// lambdas, lookups, criteria, volatile selectors and nested dynamic
/// references.
#[test]
fn round_six_no_reader_spelling_hides_a_live_cell() {
    let readers: &[(&str, &[(&str, &str)])] = &[
        ("=b1", &[]),
        ("='Sheet1'!B1", &[]),
        ("=SUM((A1,B1))", &[]),
        ("=A1:C1 B1:B3", &[]),
        ("=@B1:B1", &[]),
        ("=Rel", &[("Rel", "Sheet1!B1")]),
        ("=Rel", &[("Rel", "Sheet1!A1")]),
        ("=LAMBDA(x,x&B1)(1)", &[]),
        ("=INDIRECT(\"R1C2\",FALSE)", &[]),
        ("=INDIRECT(ADDRESS(1,2))", &[]),
        ("=OFFSET(INDIRECT(\"A1\"),0,1)", &[]),
        ("=INDIRECT(\"Sheet1!B\"&ROW(A1))", &[]),
        ("=INDIRECT(IF(RAND()>2,\"A1\",\"B1\"))", &[]),
        ("=IF(RAND()>2,B1,0)", &[]),
        ("=OFFSET(A1,0,1,1,1)", &[]),
        ("=SUM(OFFSET(A1,0,0,1,3))", &[]),
        ("=SUM(A1:INDEX(C1:C3,1))", &[]),
        ("=SUM(A1:B1:C1)", &[]),
        ("=XLOOKUP(\"HOLD\",B1:B3,B1:B3)", &[]),
        ("=VLOOKUP(\"HOLD\",B1:C2,1,FALSE)", &[]),
        ("=MATCH(\"HOLD\",A1:C1,0)", &[]),
        ("=COUNTIF(A1:C1,\"HOLD\")", &[]),
        ("=SUMIFS(C1:C1,B1:B1,\"HOLD\")", &[]),
        ("=COUNTBLANK(A1:C1)", &[]),
        ("=ISBLANK(B1)", &[]),
        ("=ISTEXT(B1)", &[]),
        ("=FORMULATEXT(B1)", &[]),
        ("=SUBTOTAL(3,B1:B2)", &[]),
        ("=CHOOSE(1,B1,C1)", &[]),
        ("=SWITCH(B1,\"HOLD\",1,2)", &[]),
        ("=IFS(B1=\"HOLD\",1,TRUE,2)", &[]),
        ("=IFERROR(B1+1,0)", &[]),
        ("=TEXTJOIN(\",\",TRUE,A1:C1)", &[]),
        ("=LET(r,A1:C1,INDEX(r,1,2))", &[]),
        ("=INDEX((A1:C1,A2:C2),1,2,1)", &[]),
        ("=INDEX(A1:C3,1,0)", &[]),
        ("=TRANSPOSE(A1:C1)", &[]),
        ("=FILTER(A1:C1,A1:C1<>\"\")", &[]),
        ("=UNIQUE(B1:B3)", &[]),
        ("=SORT(B1:B3)", &[]),
        ("=B1#", &[]),
        ("=ROWS(B1:B3)", &[]),
        ("=B1=\"HOLD\"", &[]),
    ];
    let live = |case: &Case, at: Addr| {
        let digest = digest(case);
        let scalar = ["p", "k"]
            .iter()
            .flat_map(|kind| digest[*kind].as_array().unwrap().clone())
            .any(|e| {
                (e[1].as_u64(), e[2].as_i64(), e[3].as_i64())
                    == (
                        Some(u64::from(at.0)),
                        Some(i64::from(at.1)),
                        Some(i64::from(at.2)),
                    )
            });
        let routed = scalar || in_table(digest["t"].as_array().unwrap(), case, at);
        (!routed).then(|| moves(case, at)).flatten()
    };
    let mut read = 0;
    for (reader, names) in readers {
        for host in [(1, 9, 9), (1, 3, 4)] {
            let cells = [
                (1, 1, 2, "HOLD"),
                (1, 5, 5, "Qty"),
                (1, 6, 5, "3"),
                (host.0, host.1, host.2, *reader),
            ];
            let case = book(&cells, names);
            assert_eq!(live(&case, (1, 1, 2)), None, "{reader} at {host:?}");
            read += usize::from(moves(&case, (1, 1, 2)).is_some());
        }
    }
    assert!(read > 50, "only {read} of the readers read the cell");
    let quoted = Case {
        sheets: vec![(1, "Sheet1".into()), (5, "Q1 Data".into())],
        names: Vec::new(),
        cells: [
            ((5, 1, 2), "HOLD".to_string()),
            ((1, 4, 4), "='Q1 Data'!B1".to_string()),
        ]
        .into(),
    };
    assert_eq!(live(&quoted, (5, 1, 2)), None);
    assert!(moves(&quoted, (5, 1, 2)).is_some());
    let indirect = Case {
        cells: [
            ((5, 1, 2), "HOLD".to_string()),
            ((5, 9, 9), "=INDIRECT(\"'Q1 Data'!B1\")".to_string()),
        ]
        .into(),
        ..quoted
    };
    assert_eq!(live(&indirect, (5, 1, 2)), None);
    assert!(moves(&indirect, (5, 1, 2)).is_some());
}

/// Round seven: `=SUMIFS(A1:A2,D1,"SHIP")` walks A1:A2 and reads D1 and D2.
/// Only the criterion's own value shows it: D2 = `SHIP` moves the sum.
#[test]
fn round_seven_a_criteria_range_is_read_in_the_walked_shape() {
    let case = book(
        &[
            (1, 2, 1, "7"),
            (1, 2, 4, "HOLD"),
            (1, 5, 7, "=SUMIFS(A1:A2,D1,\"SHIP\")"),
        ],
        &[],
    );
    assert_eq!(
        digest(&case)["t"],
        serde_json::json!([[1, 2, 1, 2, ["7"]], [1, 2, 4, 2, ["HOLD"]]])
    );
    assert!(moves(&case, (1, 2, 4)).is_some_and(|m| m.contains("\"SHIP\"")));
    assert_eq!(check(&case, &mut Tally::default()), Vec::<String>::new());
    // Without the formula the same cell is a note.
    let quiet = book(&[(1, 2, 1, "7"), (1, 2, 4, "HOLD")], &[]);
    assert_eq!(
        digest(&quiet)["t"],
        serde_json::json!([[1, 2, 1, 2, ["7"]]])
    );
    assert_eq!(check(&quiet, &mut Tally::default()), Vec::<String>::new());
}

/// Every criteria function, in each argument layout and both directions,
/// routes the note that only its implicit extent reaches; the layouts that
/// walk the authored range itself leave it alone.
#[test]
fn round_seven_every_criteria_function_reads_its_implicit_extent() {
    // Down: A1:A4 walked, C1 or C1:C2 followed, the note at C4.
    // Across: A8:D8 walked, A10 followed, the note at D10.
    let cells = |formula: &'static str| {
        book(
            &[
                (1, 1, 1, "1"),
                (1, 2, 1, "2"),
                (1, 3, 1, "3"),
                (1, 4, 1, "4"),
                (1, 1, 3, "x"),
                (1, 4, 3, "note"),
                (1, 8, 1, "1"),
                (1, 8, 2, "2"),
                (1, 8, 3, "3"),
                (1, 8, 4, "4"),
                (1, 10, 4, "note"),
                (7, 3, 3, "note"),
                (1, 14, 7, formula),
            ],
            &[("Walked", "Sheet1!$A$1:$A$4"), ("Follows", "Sheet1!$C$1")],
        )
    };
    let routed = |case: &Case, at: Addr| in_table(digest(case)["t"].as_array().unwrap(), case, at);
    let (down, across, other) = ((1, 4, 3), (1, 10, 4), (7, 3, 3));
    for (formula, reached) in [
        ("=SUMIFS(A1:A4,C1,\"SHIP\")", Some(down)),
        ("=SUMIFS(A1:A4,C1:C2,\"SHIP\")", Some(down)),
        ("=SUMIFS(A1:A4,A1:A4,\">0\",C1,\"SHIP\")", Some(down)),
        ("=AVERAGEIFS(A1:A4,C1,\"SHIP\")", Some(down)),
        ("=MINIFS(A1:A4,C1,\"SHIP\")", Some(down)),
        ("=MAXIFS(A1:A4,C1,\"SHIP\")", Some(down)),
        ("=COUNTIFS(A1:A4,\">0\",C1,\"SHIP\")", Some(down)),
        ("=SUMIF(C1,\"SHIP\",A1:A4)", Some(down)),
        ("=AVERAGEIF(C1,\"SHIP\",A1:A4)", Some(down)),
        ("=SUMIFS(Walked,Follows,\"SHIP\")", Some(down)),
        ("=SUMIFS(IF(1=1,A1:A4,A1),C1,\"SHIP\")", Some(down)),
        ("=SUMIFS(OFFSET(A1,0,0,4,1),C1,\"SHIP\")", Some(down)),
        ("=SUMIFS(A1:A4,INDIRECT(\"C1\"),\"SHIP\")", Some(down)),
        ("=SUMIFS(A8:D8,A10,\"SHIP\")", Some(across)),
        ("=COUNTIFS(A8:D8,\">0\",A10,\"SHIP\")", Some(across)),
        ("=SUMIF(A10,\"SHIP\",A8:D8)", Some(across)),
        ("=SUMIFS(A1:A4,S7!C1:C1,\"SHIP\")", Some(other)),
        ("=SUMIFS(A:A,C1,\"SHIP\")", Some(down)),
        // The authored range is the walked one: nothing beyond it is read.
        ("=COUNTIF(C1,\"SHIP\")", None),
        ("=SUMIF(C1,\"SHIP\")", None),
        ("=AVERAGEIF(C1,\">0\")", None),
        ("=COUNTIFS(C1,\"x\",A1:A4,\">0\")", None),
        ("=SUMIFS(C1,A1:A4,\">0\")", None),
        ("=SUMIF(A1:A4,\">0\",C1)", None),
    ] {
        let case = cells(formula);
        for note in [down, across, other] {
            assert_eq!(
                routed(&case, note),
                reached == Some(note),
                "{formula}: the note at {note:?}"
            );
        }
        assert_eq!(
            check(&case, &mut Tally::default()),
            Vec::<String>::new(),
            "{formula}"
        );
    }
}

/// A criterion kept in a cell is found by its value, and a criteria function
/// inside a named function, whose ranges are parameters, by treating what
/// it reads as unbounded.
#[test]
fn round_seven_criteria_in_cells_and_named_functions() {
    let routed = |case: &Case, at: Addr| in_table(digest(case)["t"].as_array().unwrap(), case, at);
    let cells = |formula: &'static str| {
        [
            (1, 1, 5, "1"),
            (1, 2, 5, "2"),
            (1, 3, 5, "3"),
            (1, 4, 5, "4"),
            (1, 4, 2, "note"),
            (1, 1, 8, "SHIP"),
            (1, 9, 9, formula),
        ]
    };
    for (formula, names) in [
        ("=SUMIFS(E1:E4,B1,H1)", vec![]),
        (
            "=G(E1:E4,B1)",
            vec![("G", "LAMBDA(a,b,SUMIFS(a,b,\"SHIP\"))")],
        ),
        ("=F(\"B4\")", vec![("F", "LAMBDA(x,INDIRECT(x))")]),
        ("=F(B3)", vec![("F", "LAMBDA(x,OFFSET(x,1,0))")]),
        ("=LAMBDA(a,b,SUMIFS(a,b,\"SHIP\"))(E1:E4,B1)", vec![]),
        ("=LET(a,E1:E4,b,B1,SUMIFS(a,b,\"SHIP\"))", vec![]),
        ("=SUMIFS(INDEX(E1:E4,0,1),B1,\"SHIP\")", vec![]),
        ("=SUMIFS(E1:E4,CHOOSE(1,B1,C1),\"SHIP\")", vec![]),
        (
            "=SUMIFS(E1:E4,Nm,\"SHIP\")",
            vec![("Nm", "OFFSET(Sheet1!$B$1,0,0)")],
        ),
    ] {
        let case = book(&cells(formula), &names);
        assert!(moves(&case, (1, 4, 2)).is_some(), "{formula}: not live");
        assert!(routed(&case, (1, 4, 2)), "{formula}: no route");
        assert_eq!(
            check(&case, &mut Tally::default()),
            Vec::<String>::new(),
            "{formula}"
        );
    }
}

/// A black-box sweep for reshaping this engine does not model: functions
/// of two or more ranges, called with ranges of different sizes, next to a
/// note that only an implicit extent could reach. The checker knows nothing
/// of implicit extents; it writes the probes into every unrouted cell.
#[test]
fn round_seven_no_function_reads_an_unrouted_implicit_extent() {
    let pairs = [
        // (long, short, the notes an extent of the short one would reach)
        ("A1:A4", "C1:C2", "down"),
        ("A8:D8", "A10:B10", "across"),
    ];
    let templates = [
        "=SUMIFS({L},{S},\">0\")",
        "=SUMIFS({S},{L},\">0\")",
        "=COUNTIFS({L},\">0\",{S},\">0\")",
        "=COUNTIFS({S},\">0\",{L},\">0\")",
        "=SUMIF({S},\">0\",{L})",
        "=SUMIF({L},\">0\",{S})",
        "=AVERAGEIF({S},\">0\",{L})",
        "=AVERAGEIF({L},\">0\",{S})",
        "=AVERAGEIFS({L},{S},\">0\")",
        "=MAXIFS({L},{S},\">0\")",
        "=MINIFS({L},{S},\">0\")",
        "=SUMPRODUCT({L},{S})",
        "=SUMPRODUCT({S},{L})",
        "=SUMX2MY2({L},{S})",
        "=SUMX2PY2({S},{L})",
        "=SUMXMY2({L},{S})",
        "=XLOOKUP(4,{L},{S})",
        "=XLOOKUP(6,{S},{L})",
        "=XLOOKUP(4,{L},{S},0,-1,2)",
        "=LOOKUP(4,{L},{S})",
        "=LOOKUP(6,{S},{L})",
        "=INDEX({S},4,1)",
        "=INDEX({S},1,4)",
        "=INDEX(({S},{L}),4,1,1)",
        "=MATCH(4,{L},0)+MATCH(6,{S},0)",
        "=XMATCH(4,{L})",
        "=VLOOKUP(5,{S},4,FALSE)",
        "=HLOOKUP(5,{S},4,FALSE)",
        "=CORREL({L},{S})",
        "=COVARIANCE.P({L},{S})",
        "=COVARIANCE.S({S},{L})",
        "=PEARSON({L},{S})",
        "=RSQ({L},{S})",
        "=SLOPE({L},{S})",
        "=INTERCEPT({S},{L})",
        "=FORECAST(1,{L},{S})",
        "=STEYX({L},{S})",
        "=T.TEST({L},{S},2,1)",
        "=F.TEST({L},{S})",
        "=CHISQ.TEST({L},{S})",
        "=XNPV(0.1,{L},{S})",
        "=XIRR({L},{S})",
        "=NPV(0.1,{S},{L})",
        "=MIRR({L},0.1,0.1)+SUM({S})",
        "=SUM(FILTER({L},{S}>0))",
        "=SUM(SORTBY({L},{S}))",
        "=SUM({L}*{S})",
        "=SUM({L}+{S})",
        "=SUM(IF({S}>0,{L},0))",
        "=SUM(MMULT({L},{S}))",
        "=SUM(TAKE({S},4))",
        "=SUM(DROP({S},-4))",
        "=SUM(CHOOSEROWS({S},1,2))",
        "=SUM(EXPAND({S},4,4,0))",
        "=SUM(HSTACK({L},{S}))",
        "=SUM(VSTACK({L},{S}))",
        "=SUM(TRANSPOSE({S}))",
        "=NETWORKDAYS(1,30,{S})",
        "=WORKDAY(1,5,{S})",
        "=PERCENTRANK.INC({S},5)",
        "=RANK(5,{S})",
        "=SUM(FREQUENCY({L},{S}))",
        "=SUBTOTAL(9,{L},{S})",
        "=AGGREGATE(9,0,{L},{S})",
        "=DSUM({L},1,{S})",
        "=DCOUNT({S},1,{L})",
        "=SUM({S}#)",
        "=SUM({S} {L})",
        "=SUM(({S},{L}))",
        "=TEXTJOIN(\",\",TRUE,{S})",
        "=CONCAT({S},{L})",
        "=AND({S},{L})",
        "=COUNTA({S})+COUNTBLANK({L})",
    ];
    let mut evaluated = 0;
    for (long, short, direction) in pairs {
        for template in templates {
            let formula = template.replace("{L}", long).replace("{S}", short);
            let case = book(
                &[
                    (1, 1, 1, "1"),
                    (1, 2, 1, "2"),
                    (1, 3, 1, "3"),
                    (1, 4, 1, "4"),
                    (1, 1, 3, "5"),
                    (1, 2, 3, "6"),
                    (1, 4, 3, "note"),
                    (1, 6, 3, "note"),
                    (1, 1, 6, "note"),
                    (1, 8, 1, "1"),
                    (1, 8, 2, "2"),
                    (1, 8, 3, "3"),
                    (1, 8, 4, "4"),
                    (1, 10, 1, "5"),
                    (1, 10, 2, "6"),
                    (1, 10, 4, "note"),
                    (1, 10, 6, "note"),
                    (1, 12, 1, "note"),
                    (1, 16, 8, &formula),
                ],
                &[],
            );
            let value = load(&case).unwrap().cell_value(0, 16, 8);
            evaluated += usize::from(!matches!(value, Ok(CellValue::Error(_)) | Err(_)));
            assert_eq!(
                check(&case, &mut Tally::default()),
                Vec::<String>::new(),
                "{formula} ({direction}) = {value:?}"
            );
        }
    }
    assert!(
        evaluated > 60,
        "only {evaluated} of the calls returned a value"
    );
}

/// CHIS-69: a named function that reads through `INDIRECT`, handed to `MAP`
/// as a callback and not called by name. The cell it reads had no route,
/// and the counterfactual never tried the text its comparison folds to.
#[test]
fn round_eight_a_named_callback_reads_what_its_definition_reads() {
    let permit = (
        "Permit",
        "LAMBDA(addr,IF(INDIRECT(addr)=\"SH\"&\"IP\",7,0))",
    );
    let step = ("Step", "LAMBDA(acc,a,acc+IF(INDIRECT(a)=\"SHIP\",7,0))");
    let routed = |case: &Case| {
        let digest = digest(case);
        ["p", "k"].iter().any(|kind| {
            digest[kind]
                .as_array()
                .unwrap()
                .iter()
                .any(|e| e.as_array().unwrap()[1..] == [1, 2, 4].map(Value::from))
        }) || in_table(digest["t"].as_array().unwrap(), case, (1, 2, 4))
    };
    for (formula, names) in [
        ("=MAP({\"D2\"},Permit)", vec![permit]),
        ("=Permit(\"D2\")", vec![permit]),
        ("=SUM(MAP({\"D2\"},Permit))", vec![permit]),
        ("=LET(f,Permit,MAP({\"D2\"},f))", vec![permit]),
        ("=LET(f,Permit,f(\"D2\"))", vec![permit]),
        ("=LAMBDA(f,f(\"D2\"))(Permit)", vec![permit]),
        ("=MAP({\"D2\"},IF(TRUE,Permit,Permit))", vec![permit]),
        ("=MAP({\"D2\"},Alias)", vec![permit, ("Alias", "Permit")]),
        (
            "=Outer(\"D2\")",
            vec![permit, ("Outer", "LAMBDA(x,MAP(x,Permit))")],
        ),
        (
            "=Outer(\"D2\")",
            vec![permit, ("Outer", "LAMBDA(x,Permit(x))")],
        ),
        ("=REDUCE(0,{\"D2\"},Step)", vec![step]),
        ("=SCAN(0,{\"D2\"},Step)", vec![step]),
        (
            "=MAKEARRAY(1,1,Make)",
            vec![(
                "Make",
                "LAMBDA(q,z,IF(INDIRECT(\"D\"&(q+1))=UPPER(\"ship\"),7,0))",
            )],
        ),
        (
            "=Dyn",
            vec![("Dyn", "IF(INDIRECT(\"D2\")=CONCAT(\"SH\",\"IP\"),7,0)")],
        ),
        (
            "=MAP({\"D2\"},LAMBDA(a,IF(INDIRECT(a)=\"SH\"&\"IP\",7,0)))",
            vec![],
        ),
    ] {
        let case = book(&[(1, 2, 4, "HOLD"), (1, 5, 7, formula)], &names);
        let moved = moves(&case, (1, 2, 4)).unwrap_or_default();
        assert!(moved.contains("\"SHIP\""), "{formula}: {moved:?}");
        assert!(routed(&case), "{formula}: no route");
        assert_eq!(
            check(&case, &mut Tally::default()),
            Vec::<String>::new(),
            "{formula}"
        );
    }
}

/// The probes include what constant text comes to, wherever it is written.
#[test]
fn round_eight_probes_fold_constant_text() {
    for (formula, folded) in [
        ("=IF(A1=\"SH\"&\"IP\",1,0)", "SHIP"),
        ("=IF(\"S\"&\"HI\"&\"P\"=A1,1,0)", "SHIP"),
        ("=IF(A1=UPPER(\"ship\"),1,0)", "SHIP"),
        ("=IF(A1=CONCAT(\"SH\",\"IP\"),1,0)", "SHIP"),
        ("=IF(A1=LEFT(\"SHIPPED\",2+2),1,0)", "SHIP"),
        ("=COUNTIF(A1:A2,\">\"&5+1)", "7"),
        ("=COUNTIF(A1:A2,\"SH\"&\"I*\")", "SHI"),
        ("=IF(A1=3*4,1,0)", "12"),
        ("=IF(AND(A1<>\"\",A1=TRIM(\" x y \")),1,0)", "x y"),
        ("=Held(A1)", "SHIP"),
    ] {
        let case = book(
            &[(1, 3, 3, formula)],
            &[("Held", "LAMBDA(v,IF(v=\"SH\"&\"IP\",1,0))")],
        );
        let probes = probes(&case);
        assert!(probes.iter().any(|p| p == folded), "{formula}: {probes:?}");
    }
    // Nothing that reads a cell or depends on its place is folded.
    let case = book(&[(1, 3, 3, "=IF(A1=B1&\"x\",ROW()+1,Nm&\"y\")")], &[]);
    let mut parts = Vec::new();
    let text: Vec<char> = case.cells[&(1, 3, 3)][1..].chars().collect();
    constant_parts(&case, &text, 0, &mut parts);
    assert_eq!(parts, Vec::<String>::new());
}

/// A name whose definition holds a dynamic read leaves no cell exempt, a
/// plain name included: the note is inert and still has a route. Written
/// into the formula itself, the same read is placed by the lineage graph
/// and the note needs none.
#[test]
fn round_eight_a_name_with_a_dynamic_read_exempts_nothing() {
    let routed = |case: &Case| in_table(digest(case)["t"].as_array().unwrap(), case, (1, 9, 2));
    let read = "IF(INDIRECT(\"D2\")=\"SHIP\",7,0)";
    let cells = |formula: &'static str| [(1, 2, 4, "HOLD"), (1, 9, 2, "note"), (1, 5, 7, formula)];
    let inline = book(&cells("=IF(INDIRECT(\"D2\")=\"SHIP\",7,0)"), &[]);
    assert!(moves(&inline, (1, 9, 2)).is_none());
    assert!(!routed(&inline));
    for (formula, names) in [
        ("=Dyn", vec![("Dyn", read)]),
        ("=Via+0", vec![("Dyn", read), ("Via", "Dyn")]),
        ("=LET(v,Dyn,v)", vec![("Dyn", read)]),
        (
            "=MAP({\"D2\"},Permit)",
            vec![("Permit", "LAMBDA(a,IF(INDIRECT(a)=\"SHIP\",7,0))")],
        ),
    ] {
        let case = book(&cells(formula), &names);
        assert!(moves(&case, (1, 9, 2)).is_none(), "{formula}");
        assert!(routed(&case), "{formula}: the note has no route");
    }
}
