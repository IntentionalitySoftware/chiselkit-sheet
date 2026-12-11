//! M4: the semantic catalogue (`describe_model`) and scoped patches
//! (`apply_semantic_patch`).
//!
//! The catalogue is derived from the committed workbook only: its authored
//! inputs, IronCalc's stored formulas (whose per-sheet shared-formula index is
//! IronCalc's own copy-translation identity) and the immutable schema names.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Arc;

use engine_base::types::Cell;
use serde::Serialize;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::{CellValue, Edit, MutationDiff, RowDelta, Workbook};

/// One labelled cell: `[label,sheet_id,row,col]`.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct Entry {
    pub label: String,
    pub sheet_id: u32,
    pub row: i32,
    pub col: i32,
}

impl Serialize for Entry {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        (&self.label, self.sheet_id, self.row, self.col).serialize(s)
    }
}

/// A header-led block: `[sheet_id,header_row,first_col,last_data_row,headers]`.
#[derive(Debug, Clone)]
pub(crate) struct Table {
    pub sheet_id: u32,
    pub header_row: i32,
    pub first_col: i32,
    pub last_row: i32,
    pub headers: Vec<String>,
}

impl Serialize for Table {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        (
            self.sheet_id,
            self.header_row,
            self.first_col,
            self.last_row,
            &self.headers,
        )
            .serialize(s)
    }
}

/// One copied formula rectangle and its top-left authored formula.
#[derive(Debug, Clone)]
struct Template {
    sheet_id: u32,
    top: i32,
    left: i32,
    bottom: i32,
    right: i32,
    anchor: String,
}

impl Serialize for Template {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        (
            self.sheet_id,
            self.top,
            self.left,
            self.bottom,
            self.right,
            &self.anchor,
        )
            .serialize(s)
    }
}

/// The handles of one successful description, against which patches resolve.
#[derive(Debug, Clone, Default)]
pub(crate) struct Catalogue {
    sheets: Vec<(u32, String)>,
    params: Vec<Entry>,
    kpis: Vec<Entry>,
    tables: Vec<Table>,
}

#[derive(Serialize)]
struct Wire<'a> {
    s: &'a [(u32, String)],
    n: &'a [(String, String)],
    p: &'a [Entry],
    k: &'a [Entry],
    t: &'a [Table],
    f: &'a [Template],
}

/// A single-sheet rectangle named by a schema expression.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Area {
    pub sheet: String,
    pub top: i32,
    pub left: i32,
    pub bottom: i32,
    pub right: i32,
}

fn column_number(letters: &str) -> Option<i32> {
    if letters.is_empty() || letters.len() > 3 {
        return None;
    }
    let mut col = 0i32;
    for ch in letters.chars() {
        col = col * 26 + (ch.to_ascii_uppercase() as i32 - 'A' as i32 + 1);
    }
    (1..=crate::LAST_COLUMN).contains(&col).then_some(col)
}

fn cell_reference(text: &str) -> Option<(i32, i32)> {
    let text = text.strip_prefix('$').unwrap_or(text);
    let split = text.find(|c: char| !c.is_ascii_alphabetic())?;
    let (letters, rest) = text.split_at(split);
    let digits = rest.strip_prefix('$').unwrap_or(rest);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) || digits.starts_with('0') {
        return None;
    }
    let row: i32 = digits.parse().ok()?;
    let col = column_number(letters)?;
    (1..=crate::LAST_ROW).contains(&row).then_some((row, col))
}

/// Parses `Sheet!$A$1` or `'Sheet name'!$A$1:$B$2`; anything else
/// (a constant, a formula, a union) is not an area. Whole columns and rows
/// span the sheet.
pub(crate) fn parse_area(expression: &str) -> Option<Area> {
    let text = expression.trim();
    let text = text.strip_prefix('=').unwrap_or(text);
    let bang = text.rfind('!')?;
    let (sheet, area) = (&text[..bang], &text[bang + 1..]);
    let sheet = if let Some(quoted) = sheet.strip_prefix('\'').and_then(|s| s.strip_suffix('\'')) {
        if quoted.replace("''", "").contains('\'') {
            return None;
        }
        quoted.replace("''", "'")
    } else {
        if sheet.is_empty() || sheet.contains(['\'', ' ', '!', ':']) {
            return None;
        }
        sheet.to_string()
    };
    let (start, end) = match area.split_once(':') {
        Some((a, b)) => (a, b),
        None => (area, area),
    };
    let bare = |t: &str| t.strip_prefix('$').unwrap_or(t).to_string();
    let (start, end) = (bare(start), bare(end));
    let whole = |f: fn(&u8) -> bool| {
        area.contains(':')
            && [&start, &end]
                .iter()
                .all(|t| !t.is_empty() && t.as_bytes().iter().all(f))
    };
    let ((r1, c1), (r2, c2)) = if whole(u8::is_ascii_alphabetic) {
        let (c1, c2) = (column_number(&start)?, column_number(&end)?);
        ((1, c1), (crate::LAST_ROW, c2))
    } else if whole(u8::is_ascii_digit) {
        let row = |t: &str| {
            let r: i32 = t.parse().ok().filter(|_| !t.starts_with('0'))?;
            (1..=crate::LAST_ROW).contains(&r).then_some(r)
        };
        ((row(&start)?, 1), (row(&end)?, crate::LAST_COLUMN))
    } else {
        (cell_reference(&start)?, cell_reference(&end)?)
    };
    Some(Area {
        sheet,
        top: r1.min(r2),
        left: c1.min(c2),
        bottom: r1.max(r2),
        right: c1.max(c2),
    })
}

fn base64(bytes: &[u8]) -> String {
    const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let n = chunk
            .iter()
            .enumerate()
            .fold(0u32, |n, (i, b)| n | (*b as u32) << (16 - 8 * i));
        for i in 0..4 {
            if i <= chunk.len() {
                out.push(ALPHABET[(n >> (18 - 6 * i) & 63) as usize] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

/// The o200k_base token count of `text`.
#[cfg(feature = "exact_tokens")]
pub fn count_tokens(text: &str) -> usize {
    tiktoken_rs::o200k_base_singleton()
        .encode_ordinary(text)
        .len()
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Literal,
    /// IronCalc's copy-translation identity: (array anchor, shared formula index).
    Formula(bool, i32),
}

/// The authored cells of one sheet.
struct Sheet<'a> {
    id: u32,
    cells: BTreeMap<(i32, i32), (&'a str, Kind)>,
}

impl Sheet<'_> {
    fn kind(&self, at: (i32, i32)) -> Option<Kind> {
        self.cells.get(&at).map(|(_, k)| *k)
    }
    fn raw(&self, at: (i32, i32)) -> Option<&str> {
        self.cells.get(&at).map(|(r, _)| *r)
    }
    fn is_formula(&self, at: (i32, i32)) -> bool {
        matches!(self.kind(at), Some(Kind::Formula(..)))
    }
    /// Whether a formula is copied from or to its vertical neighbour.
    fn copied_vertically(&self, (r, c): (i32, i32)) -> bool {
        let kind = self.kind((r, c));
        matches!(kind, Some(Kind::Formula(..)))
            && (self.kind((r - 1, c)) == kind || self.kind((r + 1, c)) == kind)
    }
}

/// An 8-connected group of authored cells, possibly joined across single
/// blank separator rows.
#[derive(Debug, Clone)]
struct Block {
    top: i32,
    bottom: i32,
    left: i32,
    right: i32,
    rows: BTreeSet<i32>,
    header: bool,
}

fn blocks(sheet: &Sheet) -> Vec<Block> {
    let mut seen: BTreeSet<(i32, i32)> = BTreeSet::new();
    let mut out = Vec::new();
    for &start in sheet.cells.keys() {
        if !seen.insert(start) {
            continue;
        }
        let mut stack = vec![start];
        let mut block = Block {
            top: start.0,
            bottom: start.0,
            left: start.1,
            right: start.1,
            rows: BTreeSet::new(),
            header: false,
        };
        while let Some((r, c)) = stack.pop() {
            block.top = block.top.min(r);
            block.bottom = block.bottom.max(r);
            block.left = block.left.min(c);
            block.right = block.right.max(c);
            block.rows.insert(r);
            for dr in -1..=1 {
                for dc in -1..=1 {
                    let next = (r + dr, c + dc);
                    if sheet.cells.contains_key(&next) && seen.insert(next) {
                        stack.push(next);
                    }
                }
            }
        }
        out.push(block);
    }
    out.sort_by_key(|b| (b.top, b.left));
    out
}

pub(crate) struct Scan<'a> {
    book: &'a Workbook,
    sheets: Vec<Sheet<'a>>,
}

impl<'a> Scan<'a> {
    pub(crate) fn new(book: &'a Workbook) -> Self {
        let mut sheets: Vec<Sheet> = book
            .ids
            .iter()
            .map(|id| Sheet {
                id: *id,
                cells: BTreeMap::new(),
            })
            .collect();
        for (&(sheet, row, col), input) in &book.inputs {
            let stored = book
                .model
                .workbook
                .worksheet(sheet)
                .ok()
                .and_then(|w| w.cell(row, col).map(|c| c.into_owned()));
            let kind = match stored {
                Some(Cell::CellFormula { f, .. }) => Kind::Formula(false, f),
                Some(Cell::ArrayFormula { f, .. }) => Kind::Formula(true, f),
                _ => Kind::Literal,
            };
            sheets[sheet as usize]
                .cells
                .insert((row, col), (input, kind));
        }
        Scan { book, sheets }
    }

    fn is_text(&self, sheet: usize, (row, col): (i32, i32)) -> bool {
        matches!(
            self.book.cell_value(sheet as u32, row, col),
            Ok(CellValue::Text(_))
        )
    }

    /// Every header-led table and every labelled cell of one sheet.
    fn sheet_entries(
        &self,
        index: usize,
        tables: &mut Vec<Table>,
        params: &mut Vec<Entry>,
        kpis: &mut Vec<Entry>,
    ) {
        let sheet = &self.sheets[index];
        let mut found = blocks(sheet);
        for block in &mut found {
            let width = block.left..=block.right;
            // Every title is a literal; only the top-left corner of a
            // two-way grid may be blank, and then the titles may be numbers.
            let corner = sheet.kind((block.top, block.left)).is_none();
            block.header = block.rows.len() >= 2
                && block.right > block.left
                && width.clone().all(|c| match sheet.kind((block.top, c)) {
                    Some(Kind::Literal) => true,
                    None => c == block.left,
                    Some(Kind::Formula(..)) => false,
                })
                && (corner || width.clone().any(|c| self.is_text(index, (block.top, c))));
        }
        // A blank separator row inside a header-led block does not end it.
        let mut merged: Vec<Block> = Vec::new();
        for block in found {
            if let Some(table) = merged.iter_mut().rev().find(|t| {
                t.header
                    && !block.header
                    && block.top == t.bottom + 2
                    && (block.left, block.right) == (t.left, t.right)
            }) {
                table.bottom = block.bottom;
                table.rows.extend(block.rows);
                continue;
            }
            merged.push(block);
        }
        let mut emit = |label: String, at: (i32, i32)| {
            let entry = Entry {
                label,
                sheet_id: sheet.id,
                row: at.0,
                col: at.1,
            };
            match sheet.kind(at) {
                Some(Kind::Formula(..)) => kpis.push(entry),
                Some(Kind::Literal) => params.push(entry),
                None => {}
            }
        };
        for block in merged {
            let cols = block.left..=block.right;
            let label = |r: i32| {
                sheet
                    .raw((r, block.left))
                    .filter(|_| !sheet.is_formula((r, block.left)))
            };
            if block.header {
                let headers: Vec<String> = cols
                    .clone()
                    .map(|c| sheet.raw((block.top, c)).unwrap_or_default().to_string())
                    .collect();
                // A report or statement: formulas, most of them not copied
                // down a column. Each cell is addressable by its row and
                // column titles; a ledger's columns are addressed through `t`.
                let body = || {
                    (block.top + 1..=block.bottom).flat_map(|r| cols.clone().map(move |c| (r, c)))
                };
                let formulas = body().filter(|at| sheet.is_formula(*at)).count();
                let copied = body().filter(|at| sheet.copied_vertically(*at)).count();
                let statement = formulas > 0 && copied * 2 < formulas;
                if statement {
                    for r in block.top + 1..=block.bottom {
                        let Some(row_label) = label(r) else { continue };
                        for c in block.left + 1..=block.right {
                            let header = &headers[(c - block.left) as usize];
                            emit(format!("{row_label} / {header}"), (r, c));
                        }
                    }
                }
                tables.push(Table {
                    sheet_id: sheet.id,
                    header_row: block.top,
                    first_col: block.left,
                    last_row: block.bottom,
                    headers,
                });
            } else if block.right > block.left {
                // A header-less panel of labelled results.
                for &r in &block.rows {
                    let Some(row_label) = label(r) else { continue };
                    let values: Vec<i32> = (block.left + 1..=block.right)
                        .filter(|c| sheet.cells.contains_key(&(r, *c)))
                        .collect();
                    for &c in &values {
                        let name = if values.len() == 1 {
                            row_label.to_string()
                        } else {
                            format!("{row_label} / {}", column_letters(c))
                        };
                        emit(name, (r, c));
                    }
                }
            }
        }
    }

    /// The disjoint maximal rectangles of copied formulas on one sheet.
    fn templates(&self, index: usize, out: &mut Vec<Template>) {
        let sheet = &self.sheets[index];
        let mut claimed: BTreeSet<(i32, i32)> = BTreeSet::new();
        let mut component: HashMap<(i32, i32), usize> = HashMap::new();
        let mut next = 0;
        for (&start, &(_, kind)) in &sheet.cells {
            if !matches!(kind, Kind::Formula(..)) || component.contains_key(&start) {
                continue;
            }
            let mut stack = vec![start];
            component.insert(start, next);
            while let Some((r, c)) = stack.pop() {
                for n in [(r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)] {
                    if sheet.kind(n) == Some(kind) && !component.contains_key(&n) {
                        component.insert(n, next);
                        stack.push(n);
                    }
                }
            }
            next += 1;
        }
        for &(r, c) in sheet.cells.keys() {
            let Some(&id) = component.get(&(r, c)) else {
                continue;
            };
            if claimed.contains(&(r, c)) {
                continue;
            }
            let free = |at: (i32, i32), claimed: &BTreeSet<(i32, i32)>| {
                component.get(&at) == Some(&id) && !claimed.contains(&at)
            };
            let mut right = c;
            while free((r, right + 1), &claimed) {
                right += 1;
            }
            let mut bottom = r;
            while (c..=right).all(|cc| free((bottom + 1, cc), &claimed)) {
                bottom += 1;
            }
            for rr in r..=bottom {
                for cc in c..=right {
                    claimed.insert((rr, cc));
                }
            }
            if (r, c) != (bottom, right) {
                out.push(Template {
                    sheet_id: sheet.id,
                    top: r,
                    left: c,
                    bottom,
                    right,
                    anchor: sheet.raw((r, c)).unwrap_or_default().to_string(),
                });
            }
        }
    }
}

fn column_letters(mut col: i32) -> String {
    let mut out = Vec::new();
    while col > 0 {
        let rem = (col - 1) % 26;
        out.push(b'A' + rem as u8);
        col = (col - 1) / 26;
    }
    out.reverse();
    String::from_utf8(out).unwrap_or_default()
}

impl Workbook {
    fn sheet_by_name(&self, name: &str) -> Option<(u32, u32)> {
        let upper = name.to_uppercase();
        self.model
            .workbook
            .worksheets
            .iter()
            .position(|w| w.name.to_uppercase() == upper)
            .map(|i| (i as u32, self.ids[i]))
    }

    /// The schema name `name` (case-insensitive, as names are) as a
    /// single-sheet rectangle: `(sheet index, area)`.
    fn named_area(&self, name: &str) -> Result<(u32, Area), String> {
        let upper = name.to_uppercase();
        let mut found = self.names.iter().filter(|(n, _)| n.to_uppercase() == upper);
        let (Some((_, expression)), None) = (found.next(), found.next()) else {
            return Err(format!("unknown workbook name '{name}'"));
        };
        let area = parse_area(expression)
            .ok_or_else(|| format!("the name '{name}' is not a rectangular range"))?;
        let (sheet, _) = self
            .sheet_by_name(&area.sheet)
            .ok_or_else(|| format!("the name '{name}' refers to an unknown sheet"))?;
        Ok((sheet, area))
    }

    fn catalogue(&self) -> (Catalogue, Vec<Template>) {
        let scan = Scan::new(self);
        let mut tables = Vec::new();
        let mut params = Vec::new();
        let mut kpis = Vec::new();
        let mut templates = Vec::new();
        for index in 0..scan.sheets.len() {
            scan.sheet_entries(index, &mut tables, &mut params, &mut kpis);
            scan.templates(index, &mut templates);
        }
        // A single editable named cell is the parameter of that name.
        let mut named = Vec::new();
        for (name, _) in &self.names {
            let Ok((sheet, area)) = self.named_area(name) else {
                continue;
            };
            if (area.top, area.left) != (area.bottom, area.right) {
                continue;
            }
            let at = (area.top, area.left);
            if scan.sheets[sheet as usize].is_formula(at) {
                continue;
            }
            named.push(Entry {
                label: name.clone(),
                sheet_id: self.ids[sheet as usize],
                row: at.0,
                col: at.1,
            });
        }
        let places: BTreeSet<(u32, i32, i32)> =
            named.iter().map(|e| (e.sheet_id, e.row, e.col)).collect();
        params.retain(|e| !places.contains(&(e.sheet_id, e.row, e.col)));
        params.extend(named);
        let tab = |id: u32| self.ids.iter().position(|x| *x == id).unwrap_or(usize::MAX);
        let order = |e: &Entry| (tab(e.sheet_id), e.row, e.col, e.label.clone());
        params.sort_by_key(order);
        params.dedup();
        kpis.sort_by_key(order);
        tables.sort_by_key(|t| (tab(t.sheet_id), t.header_row, t.first_col));
        templates.sort_by_key(|t| (tab(t.sheet_id), t.top, t.left));
        (
            Catalogue {
                sheets: self.sheet_catalog(),
                params,
                kpis,
                tables,
            },
            templates,
        )
    }

    /// A token-minimal semantic catalogue of the committed workbook as one
    /// compact JSON object, or `Err` when the complete catalogue exceeds
    /// `token_budget` o200k_base tokens. Read-only, apart from remembering
    /// the handles of the last successful description for later patches.
    pub fn describe_model(&self, token_budget: usize) -> Result<String, String> {
        let (catalogue, templates) = self.catalogue();
        let text = serde_json::to_string(&Wire {
            s: &catalogue.sheets,
            n: &self.names,
            p: &catalogue.params,
            k: &catalogue.kpis,
            t: &catalogue.tables,
            f: &templates,
        })
        .map_err(|e| e.to_string())?;
        // A token spans at least one byte, so a short enough text always fits.
        if text.len() > token_budget {
            #[cfg(feature = "exact_tokens")]
            {
                let tokens = count_tokens(&text);
                if tokens > token_budget {
                    return Err(format!(
                        "the complete catalogue needs {tokens} o200k_base tokens, over the budget of {token_budget}"
                    ));
                }
            }
            #[cfg(not(feature = "exact_tokens"))]
            return Err(format!(
                "the complete catalogue is {} bytes, over the budget of {token_budget}, and this build \
                 cannot count o200k_base tokens exactly (feature exact_tokens)",
                text.len()
            ));
        }
        *self.handles.lock().unwrap_or_else(|e| e.into_inner()) = Some(Arc::new(catalogue));
        Ok(text)
    }

    /// Applies named parameter, KPI, table and named-range writes as one M2
    /// batch, resolved against the last successful [`Workbook::describe_model`],
    /// and returns only the scoped diff of moved outputs.
    pub fn apply_semantic_patch(
        &mut self,
        ops: &str,
        clock_ms: i64,
        seed: u64,
    ) -> Result<String, String> {
        self.apply_semantic_patch_journaled(ops, clock_ms, seed)
            .map(|(text, _)| text)
    }

    /// [`Workbook::apply_semantic_patch`], also returning the committed batch's
    /// journal entry for persistence.
    pub fn apply_semantic_patch_journaled(
        &mut self,
        ops: &str,
        clock_ms: i64,
        seed: u64,
    ) -> Result<(String, RowDelta), String> {
        let handles = self
            .handles
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        let edits = self.resolve(ops, handles.as_deref())?;
        let (diff, delta) = self.apply_batch(edits, clock_ms, seed)?;
        let kpis = handles.as_deref().map(|h| &h.kpis[..]).unwrap_or_default();
        Ok((scoped_diff(&diff, kpis)?, delta))
    }

    fn resolve(&self, ops: &str, handles: Option<&Catalogue>) -> Result<Vec<Edit>, String> {
        let ops: Value = serde_json::from_str(ops).map_err(|e| format!("ops are not JSON: {e}"))?;
        let ops = ops.as_array().ok_or("ops must be one JSON array")?;
        let described = || handles.ok_or("describe the workbook before patching it by handle");
        let mut edits = Vec::with_capacity(ops.len());
        for (i, op) in ops.iter().enumerate() {
            let fail = |why: &str| format!("operation {i}: {why}");
            let op = op.as_array().ok_or_else(|| fail("not an array"))?;
            let kind = op
                .first()
                .and_then(Value::as_str)
                .ok_or_else(|| fail("no kind"))?;
            let text = |j: usize| op.get(j).and_then(Value::as_str);
            let index = |j: usize| op.get(j).and_then(Value::as_u64);
            let (sheet_id, row, col, input) = match (kind, op.len()) {
                ("p" | "k", 4) => {
                    let handles = described()?;
                    let (Some(sheet), Some(label), Some(input)) = (text(1), text(2), text(3))
                    else {
                        return Err(fail("expected [kind,sheet_name,label,input]"));
                    };
                    let ids: Vec<u32> = handles
                        .sheets
                        .iter()
                        .filter(|(_, name)| name == sheet)
                        .map(|(id, _)| *id)
                        .collect();
                    let entries = if kind == "p" {
                        &handles.params
                    } else {
                        &handles.kpis
                    };
                    let mut found = entries
                        .iter()
                        .filter(|e| e.label == label && ids.contains(&e.sheet_id));
                    let (Some(e), None) = (found.next(), found.next()) else {
                        return Err(fail("no unique handle with that sheet and label"));
                    };
                    (e.sheet_id, e.row, e.col, input)
                }
                ("t", 5) => {
                    let handles = described()?;
                    let (Some(t), Some(header), Some(offset), Some(input)) =
                        (index(1), text(2), index(3), text(4))
                    else {
                        return Err(fail("expected [\"t\",table,header,row_offset,input]"));
                    };
                    let table = usize::try_from(t)
                        .ok()
                        .and_then(|t| handles.tables.get(t))
                        .ok_or_else(|| fail("unknown table"))?;
                    let mut found = table
                        .headers
                        .iter()
                        .enumerate()
                        .filter(|(_, h)| *h == header);
                    let (Some((c, _)), None) = (found.next(), found.next()) else {
                        return Err(fail("no unique column with that header"));
                    };
                    let rows = (table.last_row - table.header_row) as u64;
                    if offset >= rows {
                        return Err(fail("row offset outside the table"));
                    }
                    (
                        table.sheet_id,
                        table.header_row + 1 + offset as i32,
                        table.first_col + c as i32,
                        input,
                    )
                }
                ("n", 5) => {
                    let (Some(name), Some(dr), Some(dc), Some(input)) =
                        (text(1), index(2), index(3), text(4))
                    else {
                        return Err(fail("expected [\"n\",name,row_offset,col_offset,input]"));
                    };
                    let (sheet, area) = self.named_area(name).map_err(|e| fail(&e))?;
                    if dr > (area.bottom - area.top) as u64 || dc > (area.right - area.left) as u64
                    {
                        return Err(fail("offset outside the named range"));
                    }
                    (
                        self.ids[sheet as usize],
                        area.top + dr as i32,
                        area.left + dc as i32,
                        input,
                    )
                }
                _ => return Err(fail("unknown operation")),
            };
            edits.push(Edit::Set {
                sheet_id,
                row,
                col,
                input: input.to_string(),
            });
        }
        Ok(edits)
    }

    /// The workbook names installed by [`Workbook::with_schema`], verbatim.
    pub fn schema_names(&self) -> &[(String, String)] {
        &self.names
    }

    /// Resolves a durable binding against the last successful description:
    /// `["p",sheet_id,label]` or `["k",sheet_id,label]` to its current
    /// `[kind,index,sheet_name,label]` handle, or `["n",name]` to
    /// `["n",name,rows,cols,writable]`, where a range is writable when none
    /// of its cells holds a formula. Missing or ambiguous bindings fail closed.
    pub fn resolve_binding(&self, binding: &str) -> Result<String, String> {
        let key: Value = serde_json::from_str(binding).map_err(|e| e.to_string())?;
        let key = key.as_array().ok_or("a binding is a JSON array")?;
        match (key.first().and_then(Value::as_str), key.len()) {
            (Some(kind @ ("p" | "k")), 3) => {
                let (Some(sheet_id), Some(label)) = (key[1].as_u64(), key[2].as_str()) else {
                    return Err("expected [kind,stable_sheet_id,label]".into());
                };
                let handles = self
                    .handles
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .clone();
                let handles = handles.ok_or("no successful description to resolve against")?;
                let entries = if kind == "p" {
                    &handles.params
                } else {
                    &handles.kpis
                };
                let mut found = entries
                    .iter()
                    .enumerate()
                    .filter(|(_, e)| u64::from(e.sheet_id) == sheet_id && e.label == label);
                let (Some((i, e)), None) = (found.next(), found.next()) else {
                    return Err("the binding does not resolve to exactly one entry".into());
                };
                let sheet = handles
                    .sheets
                    .iter()
                    .find(|(id, _)| *id == e.sheet_id)
                    .map(|(_, name)| name.clone())
                    .ok_or("the bound sheet is gone")?;
                serde_json::to_string(&(kind, i, sheet, &e.label)).map_err(|e| e.to_string())
            }
            (Some("n"), 2) => {
                let name = key[1].as_str().ok_or("expected [\"n\",name]")?;
                let (sheet, area) = self.named_area(name)?;
                let writable = !self
                    .occupied()
                    .filter(|&(s, r, c)| {
                        s == sheet
                            && (area.top..=area.bottom).contains(&r)
                            && (area.left..=area.right).contains(&c)
                    })
                    .any(|key| self.stores_formula(key));
                let canonical = self
                    .names
                    .iter()
                    .find(|(n, _)| n.eq_ignore_ascii_case(name))
                    .map(|(n, _)| n.clone())
                    .unwrap_or_default();
                serde_json::to_string(&(
                    "n",
                    canonical,
                    area.bottom - area.top + 1,
                    area.right - area.left + 1,
                    writable,
                ))
                .map_err(|e| e.to_string())
            }
            _ => Err("unknown binding kind".into()),
        }
    }
}

/// The semantic projection of one committed M2 batch.
fn scoped_diff(diff: &MutationDiff, kpis: &[Entry]) -> Result<String, String> {
    let index: HashMap<(u32, i32, i32), usize> = kpis
        .iter()
        .enumerate()
        .map(|(i, e)| ((e.sheet_id, e.row, e.col), i))
        .collect();
    let mut moved: Vec<(usize, &CellValue, &CellValue)> = Vec::new();
    let mut other = Sha256::new();
    let mut count = 0usize;
    for change in &diff.recomputed_dependents {
        match index.get(&(change.sheet_id, change.row, change.col)) {
            Some(i) => moved.push((*i, &change.before, &change.after)),
            None => {
                count += 1;
                let record = (
                    change.sheet_id,
                    change.row,
                    change.col,
                    &change.before,
                    &change.after,
                );
                other.update(serde_json::to_vec(&record).map_err(|e| e.to_string())?);
                other.update(b"\n");
            }
        }
    }
    moved.sort_by_key(|(i, ..)| *i);
    let ids: Vec<usize> = moved.iter().map(|(i, ..)| *i).collect();
    let numeric = moved
        .iter()
        .all(|(_, a, b)| matches!((a, b), (CellValue::Number(_), CellValue::Number(_))));
    let values = if numeric {
        let mut bytes = Vec::with_capacity(moved.len() * 16);
        for (_, before, after) in &moved {
            for value in [before, after] {
                if let CellValue::Number(n) = value {
                    bytes.extend_from_slice(&n.to_bits().to_be_bytes());
                }
            }
        }
        Value::String(base64(&bytes))
    } else {
        serde_json::to_value(moved.iter().map(|(_, a, b)| (a, b)).collect::<Vec<_>>())
            .map_err(|e| e.to_string())?
    };
    #[derive(Serialize)]
    struct Scoped {
        tx: u64,
        k: (Vec<usize>, Value),
        other: (usize, String),
    }
    serde_json::to_string(&Scoped {
        tx: diff.tx_id,
        k: (ids, values),
        other: (count, base64(&other.finalize())),
    })
    .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_matches_the_standard_padded_alphabet() {
        assert_eq!(base64(b""), "");
        assert_eq!(base64(b"f"), "Zg==");
        assert_eq!(base64(b"fo"), "Zm8=");
        assert_eq!(base64(b"foo"), "Zm9v");
        assert_eq!(
            base64(&Sha256::digest(b"")),
            "47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="
        );
        let pair: Vec<u8> = [1f64, 2f64]
            .iter()
            .flat_map(|n| n.to_bits().to_be_bytes())
            .collect();
        assert_eq!(base64(&pair), "P/AAAAAAAABAAAAAAAAAAA==");
    }

    fn book() -> Workbook {
        let sheets = [
            (1, "Sheet1".to_string()),
            (40, "Inputs".to_string()),
            (9, "Report".to_string()),
        ];
        let names = [
            ("Rate".to_string(), "Inputs!$C$5".to_string()),
            ("Window".to_string(), "Inputs!$B$9:$C$10".to_string()),
            ("Total".to_string(), "'Report'!$C$3".to_string()),
        ];
        let mut book = Workbook::with_schema(&sheets, &names).unwrap();
        let mut cells = vec![
            (40, 2, 2, "Setup"),
            (40, 4, 2, "Name"),
            (40, 4, 3, "Value"),
            (40, 5, 2, "Rate"),
            (40, 5, 3, "0.5"),
            (40, 6, 2, "Floor"),
            (40, 6, 3, "3"),
            (9, 1, 2, "Figures"),
            (9, 3, 2, "Units total"),
            (9, 3, 3, "=SUM(Sheet1!D2:D6)"),
            (9, 4, 2, "Scaled"),
            (9, 4, 3, "=C3*Rate"),
            (1, 1, 1, "Item"),
            (1, 1, 2, "Qty"),
            (1, 1, 3, "Price"),
            (1, 1, 4, "Value"),
            (1, 1, 5, "Taxed"),
            (1, 1, 6, "Grossed"),
        ];
        let rows: Vec<(i32, String, String, String, String, String)> = (2..=6)
            .map(|r| {
                (
                    r,
                    format!("item {r}"),
                    format!("{}", r * 2),
                    format!("{}.25", r),
                    format!("=B{r}*C{r}"),
                    format!("=D{r}*(1+Rate)"),
                )
            })
            .collect();
        for (r, a, b, c, d, e) in &rows {
            cells.push((1, *r, 1, a));
            cells.push((1, *r, 2, b));
            cells.push((1, *r, 3, c));
            cells.push((1, *r, 4, d));
            cells.push((1, *r, 5, e));
            cells.push((1, *r, 6, e));
        }
        let ops = cells
            .into_iter()
            .map(|(sheet_id, row, col, input)| Edit::Set {
                sheet_id,
                row,
                col,
                input: input.to_string(),
            })
            .collect();
        book.apply_batch(ops, 0, 1).unwrap();
        book
    }

    #[test]
    fn describes_tables_panels_names_and_copied_rectangles() {
        let book = book();
        let text = book.describe_model(1500).unwrap();
        let digest: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(
            digest["s"],
            serde_json::json!([[1, "Sheet1"], [40, "Inputs"], [9, "Report"]])
        );
        assert_eq!(
            digest["n"][1],
            serde_json::json!(["Window", "Inputs!$B$9:$C$10"])
        );
        // Total names a formula, so it is not an editable parameter.
        assert_eq!(digest["p"], serde_json::json!([["Rate", 40, 5, 3]]));
        assert_eq!(
            digest["k"],
            serde_json::json!([["Units total", 9, 3, 3], ["Scaled", 9, 4, 3]])
        );
        assert_eq!(
            digest["t"],
            serde_json::json!([
                [
                    1,
                    1,
                    1,
                    6,
                    ["Item", "Qty", "Price", "Value", "Taxed", "Grossed"]
                ],
                [40, 4, 2, 6, ["Name", "Value"]]
            ])
        );
        assert_eq!(
            digest["f"],
            serde_json::json!([
                [1, 2, 4, 6, 4, "=B2*C2"],
                [1, 2, 5, 6, 5, "=D2*(1+Rate)"],
                [1, 2, 6, 6, 6, "=D2*(1+Rate)"]
            ])
        );
        assert_eq!(book.describe_model(1500).unwrap(), text);
        assert!(book.describe_model(1).is_err());
        assert_eq!(book.describe_model(1500).unwrap(), text);
    }

    #[test]
    fn patches_resolve_atomically_and_scope_the_diff() {
        let mut book = book();
        assert!(book
            .apply_semantic_patch(r#"[["p","Inputs","Rate","1"]]"#, 0, 1)
            .is_err());
        assert_eq!(
            book.apply_semantic_patch("[]", 0, 1).unwrap(),
            r#"{"tx":2,"k":[[],""],"other":[0,"47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="]}"#
        );
        book.describe_model(1500).unwrap();
        for bad in [
            r#"[["p","Inputs","Rate","1"],["t",2,"Qty",0,"1"]]"#,
            r#"[["p","Inputs","Rate","1"],["t",0,"Qty",5,"1"]]"#,
            r#"[["n","Window",2,0,"1"]]"#,
            r#"[["n","Window",-1,0,"1"]]"#,
            r#"[["n","Window",0,1.0,"1"]]"#,
            r#"[["k","Report","Missing","1"]]"#,
            r#"[["p","Report","Rate","1"]]"#,
            r#"{"p":1}"#,
        ] {
            assert!(book.apply_semantic_patch(bad, 0, 1).is_err(), "{bad}");
        }
        let text = book
            .apply_semantic_patch(
                r#"[["p","Inputs","Rate","1"],["n","Window",1,1,"x"]]"#,
                0,
                1,
            )
            .unwrap();
        let diff: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(diff["tx"], 3);
        // Scaled moves from 190 * 0.5 to 190 * 1; the Taxed and Grossed cells are other.
        let pair: Vec<u8> = [95f64, 190f64]
            .iter()
            .flat_map(|n| n.to_bits().to_be_bytes())
            .collect();
        assert_eq!(diff["k"], serde_json::json!([[1], base64(&pair)]));
        assert_eq!(diff["other"][0], 10);
        assert_eq!(book.cell_input(40, 10, 3).unwrap().as_deref(), Some("x"));
        let text = book
            .apply_semantic_patch(r#"[["t",0,"Qty",0,"=1/0"]]"#, 0, 1)
            .unwrap();
        let diff: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(diff["k"][0], serde_json::json!([0, 1]));
        assert_eq!(diff["k"][1][0][1], serde_json::json!(["error", "#DIV/0!"]));
    }

    #[test]
    fn durable_bindings_resolve_to_current_handles() {
        let book = book();
        assert!(book.resolve_binding(r#"["k",9,"Scaled"]"#).is_err());
        book.describe_model(1500).unwrap();
        assert_eq!(
            book.resolve_binding(r#"["k",9,"Scaled"]"#).unwrap(),
            r#"["k",1,"Report","Scaled"]"#
        );
        assert_eq!(
            book.resolve_binding(r#"["p",40,"Rate"]"#).unwrap(),
            r#"["p",0,"Inputs","Rate"]"#
        );
        assert!(book.resolve_binding(r#"["p",1,"Rate"]"#).is_err());
        assert_eq!(
            book.resolve_binding(r#"["n","window"]"#).unwrap(),
            r#"["n","Window",2,2,true]"#
        );
        assert_eq!(
            book.resolve_binding(r#"["n","Total"]"#).unwrap(),
            r#"["n","Total",1,1,false]"#
        );
        assert!(book.resolve_binding(r#"["n","Nope"]"#).is_err());
    }

    #[test]
    fn grids_with_blank_corners_and_statements_with_copied_rows() {
        let sheets = [(1, "Sheet1".to_string()), (3, "Grid".to_string())];
        let mut book = Workbook::with_schema(&sheets, &[]).unwrap();
        let mut cells: Vec<(u32, i32, i32, String)> = vec![
            (3, 5, 4, "0.1".into()),
            (3, 5, 5, "0.2".into()),
            (3, 5, 6, "0.3".into()),
        ];
        for r in 6..=9 {
            cells.push((3, r, 3, format!("{r}")));
            for c in 4..=6 {
                let col = column_letters(c);
                cells.push((3, r, c, format!("=$C{r}*{col}$5")));
            }
        }
        // A statement: four of its ten formulas are a vertical copy.
        for (r, row) in [
            ["Line", "Q1", "Q2"],
            ["Sales", "10", "12"],
            ["Costs", "4", "5"],
            ["Margin", "=B3-B4", "=C3-C4"],
            ["Drift", "=B4-B5", "=C4-C5"],
            ["Net", "=B5*0.8", "=C5*0.7"],
            ["Check", "=B3+B4", "=C3*2"],
            ["Ratio", "=B5/B3", "=C5/C3"],
        ]
        .iter()
        .enumerate()
        {
            for (c, text) in row.iter().enumerate() {
                cells.push((1, r as i32 + 2, c as i32 + 1, text.to_string()));
            }
        }
        let ops = cells
            .into_iter()
            .map(|(sheet_id, row, col, input)| Edit::Set {
                sheet_id,
                row,
                col,
                input,
            })
            .collect();
        book.apply_batch(ops, 0, 1).unwrap();
        let digest: Value = serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap();
        assert_eq!(
            digest["t"],
            serde_json::json!([
                [1, 2, 1, 9, ["Line", "Q1", "Q2"]],
                [3, 5, 3, 9, ["", "0.1", "0.2", "0.3"]]
            ])
        );
        assert_eq!(
            digest["f"],
            serde_json::json!([
                [1, 5, 2, 6, 3, "=B3-B4"],
                [1, 9, 2, 9, 3, "=B5/B3"],
                [3, 6, 4, 9, 6, "=$C6*D$5"]
            ])
        );
        assert_eq!(digest["k"].as_array().unwrap().len(), 10);
        assert_eq!(digest["p"].as_array().unwrap().len(), 4);
        assert_eq!(digest["k"][0], serde_json::json!(["Margin / Q1", 1, 5, 2]));
        assert_eq!(digest["p"][0], serde_json::json!(["Sales / Q1", 1, 3, 2]));
    }

    #[test]
    fn areas_are_single_sheet_rectangles() {
        let area = |top, left, bottom, right, sheet: &str| Area {
            sheet: sheet.into(),
            top,
            left,
            bottom,
            right,
        };
        assert_eq!(
            parse_area("Drivers!$B$4"),
            Some(area(4, 2, 4, 2, "Drivers"))
        );
        assert_eq!(
            parse_area("='My ''x'''!B7:$A$6"),
            Some(area(6, 1, 7, 2, "My 'x'"))
        );
        assert_eq!(
            parse_area("D!$B:$C"),
            Some(area(1, 2, crate::LAST_ROW, 3, "D"))
        );
        assert_eq!(
            parse_area("D!4:$5"),
            Some(area(4, 1, 5, crate::LAST_COLUMN, "D"))
        );
        for bad in [
            "B4",
            "Drivers!B",
            "Drivers!B0",
            "D!0:5",
            "D!B:5",
            "0.5",
            "Drivers!A1,Drivers!B2",
            "S!A1:B",
        ] {
            assert_eq!(parse_area(bad), None, "{bad}");
        }
    }
}
