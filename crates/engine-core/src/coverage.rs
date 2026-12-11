//! Property test of the M4 read-route invariant over random small workbooks.
//!
//! Each case builds a few sheets of random blocks (text, numbers, dates,
//! booleans and formulas, with blank gaps, adjacent and diagonal contact),
//! describes it through the public API and checks the catalogue with an
//! independent route checker: every authored non-empty cell is readable at
//! its own address, except in a group of touching cells that is a single
//! cell (a title or note) or holds no literal text (an unlabelled
//! computation), and except a caption: text in the all-text rows directly
//! above a `t` field row and within its columns, each row sparser than the
//! next, which the locked round-one catalogues leave without a route. Keys are unique, `t` and `k` never write, a `p` writes
//! exactly its own cell, and the catalogue fits 1,500 tokens.
//!
//! `CORPUS` keeps every seed that once found a hole. Set
//! `M4_COVERAGE_CASES` to run more random cases than the default.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde_json::Value;

use crate::{CellValue, Edit, Workbook};

/// Seeds that found holes while the invariant was built. At round four
/// (`4225141`) 10,509 of 20,000 random cases left 28,244 authored text
/// cells without a route at their own address: all-text columns, text
/// headers over text, and text beside text.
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

const DEFAULT_CASES: u64 = 3000;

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

struct Case {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    cells: BTreeMap<(u32, i32, i32), String>,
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
fn in_table(tables: &[Value], case: &Case, (s, r, c): (u32, i32, i32)) -> bool {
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

/// Every violation of the invariant in one case, as readable lines.
fn check(seed: u64) -> Vec<String> {
    let case = generate(seed);
    let mut book = match Workbook::with_schema(&case.sheets, &case.names) {
        Ok(book) => book,
        Err(e) => return vec![format!("SKIP schema: {e}")],
    };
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
    if let Err(e) = book.apply_batch(ops, 1_700_000_000_000, 7) {
        return vec![format!("SKIP load: {e}")];
    }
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
            if region.len() < 2 || !region.iter().any(|&at| literal_text(at)) {
                continue;
            }
            let row = |r: i32| region.range((r, i32::MIN)..=(r, i32::MAX));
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
                            row(k).all(|&at| literal_text(at))
                                && row(k).count() < row(k + 1).count()
                        })
                })
            };
            for &(r, c) in &region {
                let Some(input) = raw((r, c)) else { continue };
                if caption((r, c)) {
                    continue;
                }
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
                if !(at_cell || labels || in_table(&tables, &case, (sheet_id, r, c))) {
                    problems.push(format!(
                        "no read route for {input:?} at sheet {sheet_id} {}{r}",
                        letters(c)
                    ));
                }
            }
        }
    }
    authority(&mut book, &case, &digest, &mut problems);
    problems
}

/// `t` and `k` never write or consume a transaction; each `p` writes exactly
/// its own cell.
fn authority(book: &mut Workbook, case: &Case, digest: &Value, problems: &mut Vec<String>) {
    let inputs = |book: &Workbook| -> BTreeMap<(u32, i32, i32), Option<String>> {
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

fn show(seed: u64) -> String {
    let case = generate(seed);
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
    let seeds: Vec<u64> = CORPUS
        .iter()
        .copied()
        .chain((0..cases).map(|_| base.next()))
        .collect();
    let failures: Vec<String> = seeds
        .iter()
        .filter_map(|&seed| {
            let problems = check(seed);
            (!problems.is_empty())
                .then(|| format!("seed {seed}: {}\n  {}", problems.join("; "), show(seed)))
        })
        .collect();
    for failure in &failures {
        eprintln!("{failure}");
    }
    assert!(
        failures.is_empty(),
        "{} of {} cases failed:\n{}",
        failures.len(),
        seeds.len(),
        failures[..failures.len().min(8)].join("\n")
    );
}

#[test]
fn round_five_text_column_is_a_table() {
    let mut book = Workbook::with_schema(&[(1, "Sheet1".to_string())], &[]).unwrap();
    let ops = [(4, "SKU"), (5, "BK-017")]
        .iter()
        .map(|&(row, input)| Edit::Set {
            sheet_id: 1,
            row,
            col: 1,
            input: input.into(),
        })
        .collect();
    book.apply_batch(ops, 0, 1).unwrap();
    let digest: Value = serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap();
    assert_eq!(digest["t"], serde_json::json!([[1, 4, 1, 5, ["SKU"]]]));
}
