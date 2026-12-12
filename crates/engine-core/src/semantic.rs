//! M4: the semantic catalogue (`describe_model`) and scoped patches
//! (`apply_semantic_patch`).
//!
//! The catalogue is derived from the committed workbook only: its authored
//! inputs, IronCalc's stored formulas (whose per-sheet shared-formula index is
//! IronCalc's own copy-translation identity) and the immutable schema names.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::sync::Arc;

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::parser::{new_parser_english, Node};
use engine_base::expressions::token::TokenType;
use engine_base::expressions::types::CellReferenceRC;
use engine_base::language::get_language;
use engine_base::locale::get_locale;
use engine_base::types::Cell;
use serde::Serialize;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::lineage;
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

/// A single-sheet rectangle, by tab index: the cells a workbook name denotes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Area {
    pub sheet: u32,
    pub top: i32,
    pub left: i32,
    pub bottom: i32,
    pub right: i32,
}

impl Area {
    pub(crate) fn new(sheet: u32, (r1, c1): (i32, i32), (r2, c2): (i32, i32)) -> Option<Self> {
        let rows = 1..=crate::LAST_ROW;
        let cols = 1..=crate::LAST_COLUMN;
        (rows.contains(&r1) && rows.contains(&r2) && cols.contains(&c1) && cols.contains(&c2))
            .then_some(Area {
                sheet,
                top: r1.min(r2),
                left: c1.min(c2),
                bottom: r1.max(r2),
                right: c1.max(c2),
            })
    }

    pub(crate) fn contains(&self, row: i32, col: i32) -> bool {
        (self.top..=self.bottom).contains(&row) && (self.left..=self.right).contains(&col)
    }

    pub(crate) fn is_cell(&self) -> bool {
        (self.top, self.left) == (self.bottom, self.right)
    }
}

/// The rectangle a workbook-scoped name formula denotes, read the way IronCalc
/// reads defined names when it installs them: a lone reference token naming a
/// sheet, or else the formula IronCalc's parser builds, which must be one
/// sheet-qualified reference or range with absolute corners (a relative one
/// moves with the calling cell). Anything else, such as arithmetic, a union, a
/// function or a constant, is a computed name and has no cells to write.
pub(crate) fn name_area(formula: &str, sheets: &[String]) -> Option<Area> {
    let tab = |name: &str| {
        let upper = name.to_uppercase();
        sheets
            .iter()
            .position(|s| s.to_uppercase() == upper)
            .map(|i| i as u32)
    };
    let locale = get_locale(crate::LOCALE).ok()?;
    let language = get_language("en").ok()?;
    let mut lexer = Lexer::new(formula, LexerMode::A1, locale, language);
    let (token, end) = (lexer.next_token(), lexer.next_token());
    if end == TokenType::EOF {
        let lone = match token {
            TokenType::Reference {
                sheet: Some(name),
                row,
                column,
                ..
            } => tab(&name).map(|s| (s, (row, column), (row, column))),
            TokenType::Range {
                sheet: Some(name),
                left,
                right,
            } => tab(&name).map(|s| (s, (left.row, left.column), (right.row, right.column))),
            _ => None,
        };
        if let Some((sheet, a, b)) = lone {
            return Area::new(sheet, a, b);
        }
    }
    let body = formula.strip_prefix('=').unwrap_or(formula);
    let context = CellReferenceRC {
        sheet: sheets.first()?.clone(),
        row: 1,
        column: 1,
    };
    let mut parser = new_parser_english(sheets.to_vec(), Vec::new(), HashMap::new());
    match parser.parse(body, &context) {
        Node::ReferenceKind {
            sheet_name: Some(_),
            sheet_index,
            absolute_row: true,
            absolute_column: true,
            row,
            column,
        } => Area::new(sheet_index, (row, column), (row, column)),
        Node::RangeKind {
            sheet_name: Some(_),
            sheet_index,
            absolute_row1: true,
            absolute_column1: true,
            row1,
            column1,
            absolute_row2: true,
            absolute_column2: true,
            row2,
            column2,
        } => Area::new(sheet_index, (row1, column1), (row2, column2)),
        _ => None,
    }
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    Literal,
    /// IronCalc's copy-translation identity: (array anchor, shared formula index).
    Formula(bool, i32),
    /// A value spilled by an array anchor: occupied and derived, never authored.
    Spill,
}

/// The occupied cells of one sheet: authored inputs and spill children.
struct Sheet<'a> {
    id: u32,
    cells: BTreeMap<(i32, i32), (&'a str, Kind)>,
}

impl Sheet<'_> {
    fn kind(&self, at: (i32, i32)) -> Option<Kind> {
        self.cells.get(&at).map(|(_, k)| *k)
    }
    /// The authored input of a cell, if it has one.
    fn raw(&self, at: (i32, i32)) -> Option<&str> {
        self.cells
            .get(&at)
            .filter(|(_, k)| *k != Kind::Spill)
            .map(|(r, _)| *r)
    }
    fn is_formula(&self, at: (i32, i32)) -> bool {
        matches!(self.kind(at), Some(Kind::Formula(..)))
    }
    /// Whether no occupied cell lies in rows `top..=bottom` of columns `left..=right`.
    fn blank(&self, top: i32, bottom: i32, left: i32, right: i32) -> bool {
        top > bottom
            || !self
                .cells
                .range((top, i32::MIN)..=(bottom, i32::MAX))
                .any(|(&(_, c), _)| (left..=right).contains(&c))
    }
}

/// The 4-connected groups of occupied cells. Cells that touch only at a
/// corner belong to different groups.
fn regions(sheet: &Sheet) -> Vec<BTreeSet<(i32, i32)>> {
    let mut seen: BTreeSet<(i32, i32)> = BTreeSet::new();
    let mut out = Vec::new();
    for &start in sheet.cells.keys() {
        if !seen.insert(start) {
            continue;
        }
        let mut region = BTreeSet::new();
        let mut stack = vec![start];
        while let Some((r, c)) = stack.pop() {
            region.insert((r, c));
            for next in [(r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)] {
                if sheet.cells.contains_key(&next) && seen.insert(next) {
                    stack.push(next);
                }
            }
        }
        out.push(region);
    }
    out
}

/// A header-led table (`header` is its field row) or a header-less panel.
#[derive(Debug, Clone)]
struct Block {
    header: Option<i32>,
    /// A header row that is only one plausible reading of a two-column
    /// block: its rows are also read as labelled scalars, so no field is lost
    /// whichever reading the author meant.
    also_panel: bool,
    top: i32,
    bottom: i32,
    left: i32,
    right: i32,
    cells: BTreeSet<(i32, i32)>,
}

impl Block {
    fn new(cells: BTreeSet<(i32, i32)>, header: Option<i32>) -> Option<Self> {
        let (&(top, _), &(bottom, _)) = (cells.first()?, cells.last()?);
        let left = cells.iter().map(|(_, c)| *c).min()?;
        let right = cells.iter().map(|(_, c)| *c).max()?;
        Some(Block {
            header,
            also_panel: false,
            top,
            bottom,
            left,
            right,
            cells,
        })
    }

    fn row(&self, r: i32) -> impl Iterator<Item = i32> + '_ {
        self.cells
            .range((r, i32::MIN)..=(r, i32::MAX))
            .map(|(_, c)| *c)
    }

    fn rows(&self) -> BTreeSet<i32> {
        self.cells.iter().map(|(r, _)| *r).collect()
    }
}

/// A line label with its digits erased. Statement lines are told apart by
/// their words; labels that differ only in their numbers, or not at all, are
/// numbered or repeated records. An all-digit label names no line.
fn skeleton(label: &str) -> Option<String> {
    let words: String = label.chars().filter(|c| !c.is_ascii_digit()).collect();
    let words = words.trim();
    words
        .chars()
        .any(char::is_alphabetic)
        .then(|| words.to_string())
}

/// The most cell-by-cell handles one statement may contribute. At about a dozen
/// tokens per handle, more could never fit the contract's 1,500-token budget,
/// so a larger block is a ledger, addressed in full through `t` and `f`.
const STATEMENT_HANDLES: usize = 120;

/// The most cells of one copied formula a statement may detail as KPIs. A
/// moved KPI costs about fifteen tokens of a 200-token diff, so a formula
/// copied over more records than one diff could detail computes a ledger
/// column: its records stay addressable through `t` and are summarized in
/// the diff's `other` commitment.
const KPI_COPIES: usize = 8;

/// What a formula heading reads.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Reads {
    /// No cell, name, table or other sheet: a constant or a clock.
    Nothing,
    /// Unqualified cells or ranges of the heading's own row, at least one.
    OwnRow,
    /// Anything else.
    Other,
}

/// Classifies what `formula`, standing in row `row`, reads.
fn reads(formula: &str, row: i32) -> Reads {
    let (Ok(locale), Ok(language)) = (get_locale(crate::LOCALE), get_language("en")) else {
        return Reads::Other;
    };
    let body = formula.strip_prefix('=').unwrap_or(formula);
    let mut lexer = Lexer::new(body, LexerMode::A1, locale, language);
    let mut tokens = Vec::new();
    loop {
        match lexer.next_token() {
            TokenType::EOF => break,
            token => tokens.push(token),
        }
        if tokens.len() > 256 {
            return Reads::Other;
        }
    }
    let references = tokens
        .iter()
        .any(|token| matches!(token, TokenType::Reference { .. } | TokenType::Range { .. }));
    let own = tokens.iter().enumerate().all(|(i, token)| match token {
        TokenType::Reference { sheet, row: r, .. } => sheet.is_none() && *r == row,
        TokenType::Range { sheet, left, right } => {
            sheet.is_none() && left.row == row && right.row == row
        }
        TokenType::Ident(_) => tokens.get(i + 1) == Some(&TokenType::LeftParenthesis),
        TokenType::QualifiedIdent { .. }
        | TokenType::StructuredReference { .. }
        | TokenType::Illegal(_) => false,
        _ => true,
    });
    match (own, references) {
        (true, true) => Reads::OwnRow,
        (true, false) => Reads::Nothing,
        _ => Reads::Other,
    }
}

/// Whether `formula` is one lone reference: a cell, a range or a name.
fn refers(formula: &str) -> bool {
    let (Ok(locale), Ok(language)) = (get_locale(crate::LOCALE), get_language("en")) else {
        return false;
    };
    let body = formula.strip_prefix('=').unwrap_or(formula);
    let mut lexer = Lexer::new(body, LexerMode::A1, locale, language);
    let token = lexer.next_token();
    lexer.next_token() == TokenType::EOF
        && matches!(
            token,
            TokenType::Reference { .. } | TokenType::Range { .. } | TokenType::Ident(_)
        )
}

/// The cells some formula of the committed workbook reads or could read
/// without an edit to that formula, by tab index.
#[derive(Default)]
struct Readers {
    /// A dynamic reference has no enumerable destination: any cell.
    anywhere: bool,
    /// Sheets holding a `#SPILL!` formula, which the content of any cell in
    /// its way keeps blocked: all of their cells.
    blocked: BTreeSet<u32>,
    /// Cells mentioned singly, and the current or possible destinations of
    /// dynamic references.
    cells: HashSet<(u32, i32, i32)>,
    /// Mentioned ranges, by sheet.
    ranges: HashMap<u32, Vec<lineage::Rect>>,
}

impl Readers {
    /// Every formula's static mentions (each reference, range and name it
    /// spells on any branch, names expanded, as the M3 integrity audit
    /// reads them), plus, for a formula that can read beyond its own syntax
    /// (`INDIRECT`, `OFFSET`, a computed range endpoint), the cells the M3
    /// lineage graph says it reads or may read in the committed state. The
    /// mentions include the implicit extent of a criteria range read in the
    /// shape of the range its function walks (`SUMIFS(A1:A2,D1,"x")` reads
    /// D2). A formula whose spilled values are read is read itself.
    fn new(book: &Workbook) -> Self {
        let mut out = Readers::default();
        let mut dynamic = Vec::new();
        for (key, mentions) in lineage::static_mentions(&book.model) {
            for rect in mentions.areas {
                if (rect.r1, rect.c1) == (rect.r2, rect.c2) {
                    out.cells.insert((rect.sheet, rect.r1, rect.c1));
                } else {
                    out.ranges.entry(rect.sheet).or_default().push(rect);
                }
            }
            if mentions.dynamic {
                dynamic.push(key);
            }
            out.anywhere |= mentions.unbounded;
            if book.cell_value(key.0, key.1, key.2) == Ok(CellValue::Error("#SPILL!".into())) {
                out.blocked.insert(key.0);
            }
        }
        for ranges in out.ranges.values_mut() {
            ranges.sort_unstable();
            ranges.dedup();
        }
        if !dynamic.is_empty() {
            let Ok(graph) = book.graph() else {
                out.anywhere = true;
                return out;
            };
            for key in dynamic {
                let Some(v) = graph.vertex(key) else {
                    out.anywhere = true;
                    continue;
                };
                out.anywhere |= graph.wild[v];
                for w in graph.successors(v).iter().chain(graph.possible(v)) {
                    let (sheet_id, row, col) = graph.nodes[*w as usize].cell;
                    match book.index(sheet_id) {
                        Some(sheet) => drop(out.cells.insert((sheet, row, col))),
                        None => out.anywhere = true,
                    }
                }
            }
        }
        // Reading a spilled value reads the formula that spills it.
        for (sheet, ws) in book.model.workbook.worksheets.iter().enumerate() {
            let sheet = sheet as u32;
            for (row, col, cell) in ws.sheet_data.cells() {
                if let Cell::SpillCell { a, .. } = &*cell {
                    if out.reads(sheet, row, col) {
                        out.cells.insert((sheet, a.0, a.1));
                    }
                }
            }
        }
        out
    }

    fn reads(&self, sheet: u32, row: i32, col: i32) -> bool {
        self.anywhere
            || self.blocked.contains(&sheet)
            || self.cells.contains(&(sheet, row, col))
            || self.ranges.get(&sheet).is_some_and(|ranges| {
                ranges
                    .iter()
                    .any(|r| r.r1 <= row && row <= r.r2 && r.c1 <= col && col <= r.c2)
            })
    }
}

pub(crate) struct Scan<'a> {
    book: &'a Workbook,
    sheets: Vec<Sheet<'a>>,
    /// The cells, by tab index, that a schema name denotes individually.
    named: BTreeSet<(usize, i32, i32)>,
    readers: Readers,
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
        for (index, ws) in book.model.workbook.worksheets.iter().enumerate() {
            for (row, col, cell) in ws.sheet_data.cells() {
                if matches!(*cell, Cell::SpillCell { .. }) {
                    sheets[index]
                        .cells
                        .entry((row, col))
                        .or_insert(("", Kind::Spill));
                }
            }
        }
        let named = book
            .names
            .iter()
            .filter_map(|(name, _)| book.named_area(name).ok())
            .filter(|(_, area)| area.is_cell())
            .map(|(_, area)| (area.sheet as usize, area.top, area.left))
            .collect();
        Scan {
            book,
            sheets,
            named,
            readers: Readers::new(book),
        }
    }

    /// Whether no formula reads the cell: editing or clearing it moves no
    /// other cell of the committed workbook. Only such a cell may go without
    /// a read route, see [`Scan::fallback`].
    fn unread(&self, index: usize, (row, col): (i32, i32)) -> bool {
        !self.readers.reads(index as u32, row, col)
    }

    /// Whether `(r, c)` is caption text: authored literal text that no
    /// formula reads, with no occupied cell directly left or right of it. A
    /// label beside its value (`Status | HOLD`) is a labelled line, not a
    /// caption, and so is any text a formula reads.
    fn captions(&self, index: usize, (r, c): (i32, i32)) -> bool {
        let sheet = &self.sheets[index];
        sheet.kind((r, c)) == Some(Kind::Literal)
            && self.is_text(index, (r, c))
            && !sheet.cells.contains_key(&(r, c - 1))
            && !sheet.cells.contains_key(&(r, c + 1))
            && self.unread(index, (r, c))
    }

    fn is_text(&self, sheet: usize, (row, col): (i32, i32)) -> bool {
        matches!(
            self.book.cell_value(sheet as u32, row, col),
            Ok(CellValue::Text(_))
        )
    }

    /// A cell that can title a column: a literal, a formula computing text,
    /// a computed tick (`=K3+1`) that reads only titles of its own row and is
    /// not copied into the cell below it, or a heading that reads no cell
    /// (`=YEAR(TODAY())`) over an authored value.
    fn titles(&self, index: usize, at: (i32, i32)) -> bool {
        let sheet = &self.sheets[index];
        let kind = sheet.kind(at);
        if kind == Some(Kind::Literal) {
            return true;
        }
        if !matches!(kind, Some(Kind::Formula(..))) {
            return false;
        }
        if self.is_text(index, at) {
            return true;
        }
        let below = sheet.kind((at.0 + 1, at.1));
        match sheet.raw(at).map_or(Reads::Other, |f| reads(f, at.0)) {
            Reads::OwnRow => below != kind && below != Some(Kind::Spill),
            Reads::Nothing => !matches!(below, Some(Kind::Formula(..) | Kind::Spill)),
            Reads::Other => false,
        }
    }

    /// The tables and panels of one 4-connected region. Its field row is the
    /// first row below any captions: a caption row is authored text sparser
    /// than the all-text row under it. Two or more captions above one field
    /// row title side-by-side tables; each owns the columns up to the next.
    /// A row above the field row that is not all captions (see
    /// [`Scan::captions`]) is a labelled line of its own.
    fn split(&self, index: usize, region: BTreeSet<(i32, i32)>) -> Vec<Block> {
        let sheet = &self.sheets[index];
        let Some(block) = Block::new(region, None) else {
            return Vec::new();
        };
        if block.bottom == block.top || block.right == block.left {
            return vec![block];
        }
        let text = |r: i32, literal: bool| {
            block.row(r).all(|c| {
                (!literal || sheet.kind((r, c)) == Some(Kind::Literal))
                    && self.is_text(index, (r, c))
            })
        };
        // A line above the field row, such as a total, starts with a label.
        let labelled = |r: i32| {
            sheet.kind((r, block.left)) == Some(Kind::Literal)
                && self.is_text(index, (r, block.left))
        };
        // Several captions over a field row are told apart from a sparse
        // field row over text records by the records: some value under a
        // field row is not text.
        let records = |r: i32| r + 1 > block.bottom || !text(r + 1, false);
        // A labelled line as wide as the all-text row below it is still a
        // line when one of its values cannot title a column, such as a
        // total computed from the records.
        let line = |r: i32| {
            labelled(r)
                && !block
                    .row(r)
                    .all(|c| c == block.left || self.titles(index, (r, c)))
        };
        let mut h = block.top;
        while h < block.bottom
            && (text(h, true) || labelled(h))
            && text(h + 1, false)
            && (block.row(h).count() < block.row(h + 1).count() || line(h))
            && (block.row(h).count() == 1 || records(h + 1))
        {
            h += 1;
        }
        let fields: Vec<i32> = block.row(h).collect();
        let header = h < block.bottom
            && fields.len() >= 2
            && fields.iter().all(|&c| self.titles(index, (h, c)))
            && (fields[0] != block.left || fields.iter().any(|&c| self.is_text(index, (h, c))));
        // Two columns of labelled lines under a label and a heading formula
        // that only refers to one cell or name, or reads nothing at all
        // (`Service | =RateYear` over `Site visit | =47.25*2`), are a
        // table under a computed heading or a panel of results alike.
        let heading = block.right == block.left + 1
            && h < block.bottom
            && fields == [block.left, block.right]
            && labelled(h)
            && sheet.is_formula((h, block.right))
            && !self.is_text(index, (h, block.right))
            && sheet
                .raw((h, block.right))
                .is_some_and(|f| reads(f, h) == Reads::Nothing || refers(f))
            && block
                .rows()
                .iter()
                .filter(|r| **r > h)
                .all(|&r| labelled(r));
        let header = header || heading;
        // A computed numeric heading may equally be a labelled result.
        let weak = header
            && fields
                .iter()
                .any(|&c| sheet.is_formula((h, c)) && !self.is_text(index, (h, c)));
        // Fail-safe: a block too large to list as a panel, cell by cell,
        // whose first row is authored (literals and formulas, some text) is
        // read as a table under that row, so every record stays addressable
        // through `t` even when a title is not recognized.
        let panel = block
            .cells
            .iter()
            .filter(|&&(r, c)| c > block.left && sheet.kind((r, block.left)) == Some(Kind::Literal))
            .count();
        let header = header
            || (h < block.bottom
                && fields.len() >= 2
                && panel > STATEMENT_HANDLES
                && fields.iter().all(|&c| sheet.raw((h, c)).is_some())
                && fields.iter().any(|&c| {
                    sheet.kind((h, c)) == Some(Kind::Literal) && self.is_text(index, (h, c))
                }));
        if !header {
            return vec![block];
        }
        let body: BTreeSet<(i32, i32)> = block
            .cells
            .iter()
            .filter(|(r, _)| *r >= h)
            .copied()
            .collect();
        // Lines above the field row that are not all captions are labelled
        // results of their own.
        let captions = |r: i32| block.row(r).all(|c| self.captions(index, (r, c)));
        let lines: BTreeSet<(i32, i32)> = block
            .cells
            .iter()
            .filter(|(r, _)| *r < h && !captions(*r))
            .copied()
            .collect();
        let mut out: Vec<Block> = Block::new(lines, None).into_iter().collect();
        let mut starts: Vec<i32> = if h > block.top && captions(h - 1) {
            block.row(h - 1).collect()
        } else {
            Vec::new()
        };
        if starts.len() < 2 {
            if let Some(mut table) = Block::new(body, Some(h)) {
                table.also_panel = weak && table.right == table.left + 1;
                out.push(table);
            }
            return out;
        }
        starts[0] = block.left;
        for (i, &start) in starts.iter().enumerate() {
            let end = starts.get(i + 1).map_or(block.right, |next| next - 1);
            let cells = body
                .iter()
                .filter(|(_, c)| (start..=end).contains(c))
                .copied()
                .collect();
            if let Some(mut table) = Block::new(cells, Some(h)) {
                table.left = start;
                out.push(table);
            }
        }
        out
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
        let mut blocks: Vec<Block> = regions(sheet)
            .into_iter()
            .flat_map(|region| self.split(index, region))
            .collect();
        blocks.sort_by_key(|b| (b.top, b.left));
        // Blank rows inside a table do not end it: a header-less group below,
        // in its label column and within its span, continues it when it is
        // record-shaped, holding a value under a field beside the label
        // column. A note or caption below a table is not a record, and every
        // data offset must resolve inside the records themselves. A cell the
        // schema names on its own is a separate parameter, not a record field.
        let record = |block: &Block| {
            block
                .cells
                .iter()
                .any(|&(r, c)| c > block.left && !self.is_text(index, (r, c)))
                && !block
                    .cells
                    .iter()
                    .any(|&(r, c)| self.named.contains(&(index, r, c)))
        };
        let mut merged: Vec<Block> = Vec::new();
        for block in blocks {
            if block.header.is_none() && record(&block) {
                if let Some(table) = merged.iter_mut().find(|t| {
                    t.header.is_some()
                        && t.left == block.left
                        && block.right <= t.right
                        && t.bottom < block.top
                        && sheet.blank(t.bottom + 1, block.top - 1, t.left, t.right)
                }) {
                    table.bottom = block.bottom;
                    table.cells.extend(block.cells);
                    continue;
                }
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
                _ => {}
            }
        };
        // The labelled cells of a header-less panel of results. A row may
        // pair several labels with their values: a text label after a value
        // and before another value starts a new pair.
        let label =
            |at: (i32, i32)| sheet.kind(at) == Some(Kind::Literal) && self.is_text(index, at);
        let panel = |block: &Block, emit: &mut dyn FnMut(String, (i32, i32))| {
            for r in block.rows() {
                let Some(first) = sheet
                    .raw((r, block.left))
                    .filter(|_| sheet.kind((r, block.left)) == Some(Kind::Literal))
                else {
                    continue;
                };
                let cells: Vec<i32> = block.row(r).filter(|c| *c > block.left).collect();
                let mut pairs: Vec<(&str, Vec<i32>)> = vec![(first, Vec::new())];
                for (i, &c) in cells.iter().enumerate() {
                    let previous = if i == 0 { block.left } else { cells[i - 1] };
                    let starts = label((r, c))
                        && !label((r, previous))
                        && cells.get(i + 1).is_some_and(|&next| !label((r, next)));
                    match (starts, sheet.raw((r, c))) {
                        (true, Some(text)) => pairs.push((text, Vec::new())),
                        _ => pairs.last_mut().map_or((), |(_, values)| values.push(c)),
                    }
                }
                for (row_label, values) in pairs {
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
        };
        for block in merged {
            let Some(h) = block.header else {
                panel(&block, &mut emit);
                continue;
            };
            if block.also_panel {
                panel(&block, &mut emit);
            }
            let headers: Vec<String> = (block.left..=block.right)
                .map(|c| {
                    let field = block.cells.contains(&(h, c)).then(|| sheet.raw((h, c)));
                    field.flatten().unwrap_or_default().to_string()
                })
                .collect();
            // A header repeated within one table names no column uniquely, so
            // each of its cells is also listed under the header and its own
            // address.
            for (j, header) in headers.iter().enumerate() {
                if headers.iter().filter(|x| *x == header).count() > 1 {
                    let c = block.left + j as i32;
                    for r in (h + 1..=block.bottom).filter(|r| block.cells.contains(&(*r, c))) {
                        emit(format!("{header} @{}{r}", column_letters(c)), (r, c));
                    }
                }
            }
            // A statement's lines are named in words and some of its values are
            // calculated; each cell is then addressable by its line and column
            // titles. Lines must stay distinct with their digits erased:
            // repeated or numbered labels, identifiers, numbers and spilled
            // series key records of a ledger. A ledger, or any block whose
            // per-cell handles could not fit a catalogue, is addressed in
            // full through `t` and its templates, so no cell is lost.
            let line = |r: i32| {
                let at = (r, block.left);
                (block.cells.contains(&at)
                    && sheet.kind(at) == Some(Kind::Literal)
                    && self.is_text(index, at))
                .then(|| sheet.raw(at))
                .flatten()
                .filter(|label| skeleton(label).is_some())
            };
            let body: Vec<i32> = block.rows().into_iter().filter(|r| *r > h).collect();
            let mut copies: BTreeMap<(bool, i32), usize> = BTreeMap::new();
            for &(r, c) in &block.cells {
                if let (true, true, Some(Kind::Formula(array, f))) =
                    (r > h, c > block.left, sheet.kind((r, c)))
                {
                    *copies.entry((array, f)).or_default() += 1;
                }
            }
            let mut words = BTreeSet::new();
            let statement = block
                .cells
                .iter()
                .any(|&(r, c)| r > h && sheet.is_formula((r, c)))
                && body.iter().all(|&r| {
                    line(r)
                        .and_then(skeleton)
                        .is_some_and(|word| words.insert(word))
                })
                && body
                    .iter()
                    .map(|&r| block.row(r).filter(|c| *c > block.left).count())
                    .sum::<usize>()
                    <= STATEMENT_HANDLES
                && copies.values().all(|n| *n <= KPI_COPIES);
            if statement {
                for &r in &body {
                    let Some(row_label) = line(r) else { continue };
                    for c in block.row(r).filter(|c| *c > block.left) {
                        let header = &headers[(c - block.left) as usize];
                        emit(format!("{row_label} / {header}"), (r, c));
                    }
                }
            }
            tables.push(Table {
                sheet_id: sheet.id,
                header_row: h,
                first_col: block.left,
                last_row: block.bottom,
                headers,
            });
        }
    }

    /// Read routes for the fields of one sheet that no table, parameter or
    /// KPI locates, so that no layout rule can lose a field. Every authored
    /// cell is a field unless no formula reads it ([`Scan::unread`]) and it
    /// is one of the things the locked catalogues give no route: literal
    /// text or a formula that is the only authored cell of its group of
    /// touching cells (a title or note; an unlabelled result, which has no
    /// authored label to be found under, with the values it spills); or a
    /// caption ([`Scan::captions`]) in the all-caption rows directly above a
    /// table's field row and within its columns, each such row sparser than
    /// the next. So a cell without a route is inert by construction:
    /// whatever it is changed to, no other cell moves. A field has a
    /// route at its own address when it is a `p` or `k` cell, lies in a `t`
    /// column whose header is unique in its table (header row included; a
    /// blank corner over row keys counts), or is literal text that labels the
    /// nearest cell to its right: that cell is a `p` or `k` keyed by the text
    /// (`Cash`, `Cash / Closing`) or by a schema name. Each vertical run of
    /// unrouted fields becomes a one-column table under the text directly
    /// above it, or else under its own first cell; side-by-side runs over the
    /// same rows share one table. A fallback header is always the authored
    /// input of its cell, so it never names a field wrongly.
    fn fallback(
        &self,
        index: usize,
        tables: &[Table],
        params: &[Entry],
        kpis: &[Entry],
        names: &BTreeSet<Entry>,
    ) -> Vec<Table> {
        let sheet = &self.sheets[index];
        let entries: BTreeSet<(i32, i32)> = params
            .iter()
            .chain(kpis)
            .filter(|e| e.sheet_id == sheet.id)
            .map(|e| (e.row, e.col))
            .collect();
        let mut labels: BTreeMap<(u32, i32, i32), Vec<Key>> = BTreeMap::new();
        for e in params.iter().chain(kpis).filter(|e| e.sheet_id == sheet.id) {
            labels
                .entry((e.sheet_id, e.row, e.col))
                .or_default()
                .push((e.label.as_str(), names.contains(e)));
        }
        let mut columns: BTreeSet<(i32, i32, i32)> = BTreeSet::new();
        for table in tables.iter().filter(|t| t.sheet_id == sheet.id) {
            for (j, header) in table.headers.iter().enumerate() {
                if table.headers.iter().filter(|x| *x == header).count() == 1 {
                    columns.insert((table.first_col + j as i32, table.header_row, table.last_row));
                }
            }
        }
        let in_table = |(r, c): (i32, i32)| {
            columns
                .range((c, i32::MIN, i32::MIN)..=(c, r, i32::MAX))
                .any(|&(_, top, bottom)| top <= r && r <= bottom)
        };
        let text =
            |at: (i32, i32)| sheet.kind(at) == Some(Kind::Literal) && self.is_text(index, at);
        let heads: Vec<(i32, i32, i32)> = tables
            .iter()
            .filter(|t| t.sheet_id == sheet.id)
            .map(|t| {
                (
                    t.header_row,
                    t.first_col,
                    t.first_col + t.headers.len() as i32 - 1,
                )
            })
            .collect();
        let mut fields: BTreeSet<(i32, i32)> = BTreeSet::new();
        for region in regions(sheet) {
            let authored = |at: &(i32, i32)| sheet.raw(*at).is_some_and(|raw| !raw.is_empty());
            let alone = region.iter().filter(|at| authored(at)).count() == 1;
            let row = |r: i32| region.range((r, i32::MIN)..=(r, i32::MAX));
            let caption = |(r, c): (i32, i32)| {
                heads.iter().any(|&(h, left, right)| {
                    h > r
                        && (left..=right).contains(&c)
                        && row(h).next().is_some()
                        && (r..h).all(|k| {
                            row(k).all(|&at| self.captions(index, at))
                                && row(k).count() < row(k + 1).count()
                        })
                })
            };
            let exempt = |at: (i32, i32)| {
                let shape = if sheet.is_formula(at) {
                    alone
                } else {
                    text(at) && (alone || caption(at))
                };
                shape && self.unread(index, at)
            };
            fields.extend(region.iter().filter(|at| authored(at) && !exempt(**at)));
        }
        let mut lost: BTreeMap<i32, Vec<i32>> = BTreeMap::new();
        for &(r, c) in &fields {
            if entries.contains(&(r, c)) || in_table((r, c)) {
                continue;
            }
            let row_label = text((r, c))
                && sheet.raw((r, c)).is_some_and(|raw| {
                    let line = format!("{raw} / ");
                    sheet
                        .cells
                        .range((r, c + 1)..=(r, i32::MAX))
                        .next()
                        .and_then(|(at, _)| labels.get(&(sheet.id, at.0, at.1)))
                        .is_some_and(|keys| {
                            keys.iter()
                                .any(|(key, named)| *named || *key == raw || key.starts_with(&line))
                        })
                });
            if !row_label {
                lost.entry(c).or_default().push(r);
            }
        }
        let mut runs: Vec<(i32, i32, i32)> = Vec::new();
        for (c, rows) in lost {
            let mut top = rows[0];
            for (i, &r) in rows.iter().enumerate() {
                if rows.get(i + 1) != Some(&(r + 1)) {
                    let head = if text((top - 1, c)) { top - 1 } else { top };
                    runs.push((head, r, c));
                    if let Some(&next) = rows.get(i + 1) {
                        top = next;
                    }
                }
            }
        }
        runs.sort();
        let mut out: Vec<Table> = Vec::new();
        for (top, bottom, c) in runs {
            let header = sheet.raw((top, c)).unwrap_or_default().to_string();
            if let Some(table) = out.last_mut().filter(|t| {
                (t.header_row, t.last_row) == (top, bottom)
                    && t.first_col + t.headers.len() as i32 == c
                    && !t.headers.contains(&header)
            }) {
                table.headers.push(header);
                continue;
            }
            out.push(Table {
                sheet_id: sheet.id,
                header_row: top,
                first_col: c,
                last_row: bottom,
                headers: vec![header],
            });
        }
        out
    }

    /// Disjoint rectangles covering every copied formula of one sheet.
    fn templates(&self, index: usize, out: &mut Vec<Template>) {
        let sheet = &self.sheets[index];
        let mut seen: BTreeSet<(i32, i32)> = BTreeSet::new();
        for (&start, &(_, kind)) in &sheet.cells {
            if !matches!(kind, Kind::Formula(..)) || !seen.insert(start) {
                continue;
            }
            let mut class = BTreeSet::new();
            let mut stack = vec![start];
            while let Some((r, c)) = stack.pop() {
                class.insert((r, c));
                for n in [(r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)] {
                    if sheet.kind(n) == Some(kind) && seen.insert(n) {
                        stack.push(n);
                    }
                }
            }
            if class.len() < 2 {
                continue;
            }
            for (top, left, bottom, right) in tile(&class) {
                if (top, left) != (bottom, right) {
                    out.push(Template {
                        sheet_id: sheet.id,
                        top,
                        left,
                        bottom,
                        right,
                        anchor: sheet.raw((top, left)).unwrap_or_default().to_string(),
                    });
                }
            }
        }
    }
}

type Rect = (i32, i32, i32, i32);

/// A catalogue key, and whether it is a schema name.
type Key<'a> = (&'a str, bool);

/// Each row's maximal runs, stacked down while consecutive rows share a span.
fn stacked_runs(cells: &BTreeSet<(i32, i32)>) -> Vec<Rect> {
    let mut spans: BTreeMap<(i32, i32), Vec<i32>> = BTreeMap::new();
    let mut run: Option<(i32, i32, i32)> = None;
    for &(r, c) in cells {
        run = match run {
            Some((row, left, right)) if row == r && right + 1 == c => Some((row, left, c)),
            previous => {
                if let Some((row, left, right)) = previous {
                    spans.entry((left, right)).or_default().push(row);
                }
                Some((r, c, c))
            }
        };
    }
    if let Some((row, left, right)) = run {
        spans.entry((left, right)).or_default().push(row);
    }
    let mut out = Vec::new();
    for ((left, right), rows) in spans {
        let mut top = rows[0];
        for (i, &row) in rows.iter().enumerate() {
            if rows.get(i + 1) != Some(&(row + 1)) {
                out.push((top, left, row, right));
                if let Some(&next) = rows.get(i + 1) {
                    top = next;
                }
            }
        }
    }
    out
}

/// From each uncovered cell in reading order, extend right, then down.
fn greedy(cells: &BTreeSet<(i32, i32)>) -> Vec<Rect> {
    let mut claimed: BTreeSet<(i32, i32)> = BTreeSet::new();
    let mut out = Vec::new();
    for &(r, c) in cells {
        if claimed.contains(&(r, c)) {
            continue;
        }
        let free = |at: (i32, i32), claimed: &BTreeSet<(i32, i32)>| {
            cells.contains(&at) && !claimed.contains(&at)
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
        out.push((r, c, bottom, right));
    }
    out
}

/// A disjoint tiling of one copy class by rectangles. A singleton is not a
/// template and would leave its formula undescribed, so completeness comes
/// first: the tiling with the fewest singletons wins, then the one with the
/// fewest rectangles. Row runs, column runs and the two greedy sweeps are
/// tried in that order of preference; when each strands a cell, a maximum
/// matching of adjacent cells (merged back into larger rectangles) covers
/// every cell that any pairing of neighbours can cover.
fn tile(cells: &BTreeSet<(i32, i32)>) -> Vec<Rect> {
    let transposed: BTreeSet<(i32, i32)> = cells.iter().map(|&(r, c)| (c, r)).collect();
    let back = |rects: Vec<Rect>| -> Vec<Rect> {
        rects.into_iter().map(|(t, l, b, r)| (l, t, r, b)).collect()
    };
    let singles = |rects: &Vec<Rect>| rects.iter().filter(|(t, l, b, r)| (t, l) == (b, r)).count();
    let best = [
        stacked_runs(cells),
        back(stacked_runs(&transposed)),
        greedy(cells),
        back(greedy(&transposed)),
    ]
    .into_iter()
    .enumerate()
    .min_by_key(|(i, rects)| (singles(rects), *i))
    .map(|(_, rects)| rects)
    .unwrap_or_default();
    if singles(&best) == 0 {
        return best;
    }
    let paired = coalesce(dominoes(cells));
    if (singles(&paired), paired.len()) < (singles(&best), best.len()) {
        paired
    } else {
        best
    }
}

/// A maximum matching of 4-adjacent cells (the grid is bipartite by the parity
/// of row + column), as dominoes, with any unmatched cell as a singleton.
fn dominoes(cells: &BTreeSet<(i32, i32)>) -> Vec<Rect> {
    let mut mate: BTreeMap<(i32, i32), (i32, i32)> = BTreeMap::new();
    let near = |(r, c): (i32, i32)| {
        [(r - 1, c), (r, c - 1), (r, c + 1), (r + 1, c)]
            .into_iter()
            .filter(|n| cells.contains(n))
    };
    let even: Vec<(i32, i32)> = cells
        .iter()
        .copied()
        .filter(|(r, c)| (r + c).rem_euclid(2) == 0)
        .collect();
    for &start in &even {
        if mate.contains_key(&start) {
            continue;
        }
        // Breadth-first search for an augmenting path from `start`.
        let mut parent: BTreeMap<(i32, i32), (i32, i32)> = BTreeMap::new();
        let mut queue = std::collections::VecDeque::from([start]);
        let mut end = None;
        'search: while let Some(at) = queue.pop_front() {
            for odd in near(at) {
                if parent.contains_key(&odd) {
                    continue;
                }
                parent.insert(odd, at);
                match mate.get(&odd) {
                    None => {
                        end = Some(odd);
                        break 'search;
                    }
                    Some(&next) => queue.push_back(next),
                }
            }
        }
        let Some(mut odd) = end else { continue };
        loop {
            let even = parent[&odd];
            let previous = mate.get(&even).copied();
            mate.insert(odd, even);
            mate.insert(even, odd);
            match previous {
                Some(p) if even != start => odd = p,
                _ => break,
            }
        }
    }
    let mut out = Vec::new();
    for &cell in cells {
        match mate.get(&cell) {
            Some(&other) if other < cell => {}
            Some(&other) => out.push((cell.0, cell.1, other.0, other.1)),
            None => out.push((cell.0, cell.1, cell.0, cell.1)),
        }
    }
    out
}

/// Repeatedly joins two rectangles of a disjoint tiling whose union is one
/// rectangle, so a matching over a large block keeps few templates.
fn coalesce(mut rects: Vec<Rect>) -> Vec<Rect> {
    loop {
        let before = rects.len();
        for vertical in [true, false] {
            // A rectangle by its leading edge, and the leading edge of the one
            // that would continue it below (or to the right).
            let key = |&(t, l, b, r): &Rect| if vertical { (t, l, r) } else { (l, t, b) };
            let next = |&(t, l, b, r): &Rect| {
                if vertical {
                    (b + 1, l, r)
                } else {
                    (r + 1, t, b)
                }
            };
            let mut by_start: BTreeMap<(i32, i32, i32), usize> =
                rects.iter().enumerate().map(|(i, x)| (key(x), i)).collect();
            let mut gone = vec![false; rects.len()];
            for i in 0..rects.len() {
                if gone[i] {
                    continue;
                }
                loop {
                    let x = rects[i];
                    let want = next(&x);
                    let Some(&j) = by_start.get(&want) else { break };
                    if j == i || gone[j] {
                        break;
                    }
                    let y = rects[j];
                    rects[i] = (x.0, x.1, x.2.max(y.2), x.3.max(y.3));
                    gone[j] = true;
                    by_start.remove(&want);
                }
            }
            rects = rects
                .into_iter()
                .zip(gone)
                .filter(|(_, g)| !g)
                .map(|(x, _)| x)
                .collect();
        }
        if rects.len() == before {
            rects.sort();
            return rects;
        }
    }
}
/// Makes every final key unique on its sheet, so each cell keeps a unique
/// read route under its authored label while a bare, ambiguous label binds
/// nothing. A key is qualified by appending ` @` and its own cell address.
/// A key that already ends in its own address (`Net @B4` at B4) or is a
/// schema name is canonical: it denotes that one cell, and no other entry can
/// end in the same address. Among entries sharing a key, every non-canonical
/// one is qualified, including an authored label that merely looks like
/// another cell's qualified key (`Net @B4` at B12 becomes `Net @B4 @B12`).
/// Each pass turns at least one entry canonical and never renames a canonical
/// one, so the loop ends with no duplicates among the final keys.
fn disambiguate(entries: &mut [Entry], names: &BTreeSet<Entry>) {
    let suffix = |e: &Entry| format!(" @{}{}", column_letters(e.col), e.row);
    let canonical = |e: &Entry| names.contains(e) || e.label.ends_with(&suffix(e));
    for _ in 0..=entries.len() {
        let mut groups: BTreeMap<(u32, String), Vec<usize>> = BTreeMap::new();
        for (i, e) in entries.iter().enumerate() {
            groups
                .entry((e.sheet_id, e.label.clone()))
                .or_default()
                .push(i);
        }
        let mut renamed = false;
        for members in groups.into_values().filter(|m| m.len() > 1) {
            let keep = members.iter().copied().find(|&i| canonical(&entries[i]));
            for i in members.into_iter().filter(|i| Some(*i) != keep) {
                let qualified = format!("{}{}", entries[i].label, suffix(&entries[i]));
                entries[i].label = qualified;
                renamed = true;
            }
        }
        if !renamed {
            return;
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
    fn tab_names(&self) -> Vec<String> {
        self.model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.name.clone())
            .collect()
    }

    /// The schema name `name`, matched as IronCalc matches names (upper case):
    /// `(canonical spelling, area)` when it denotes one rectangle. The area is
    /// read from the formula IronCalc installed for the name (it normalizes
    /// `(North!$B2)` to `North!$B2`), so the binding is the rectangle every
    /// caller of the name actually reads.
    fn named_area(&self, name: &str) -> Result<(String, Area), String> {
        let upper = name.to_uppercase();
        let mut found = self.names.iter().filter(|(n, _)| n.to_uppercase() == upper);
        let (Some((canonical, _)), None) = (found.next(), found.next()) else {
            return Err(format!("no unique workbook name '{name}'"));
        };
        let mut installed = self
            .model
            .workbook
            .defined_names
            .iter()
            .filter(|d| d.sheet_id.is_none() && d.name.to_uppercase() == upper);
        let (Some(installed), None) = (installed.next(), installed.next()) else {
            return Err(format!(
                "the name '{canonical}' is not installed as one workbook name"
            ));
        };
        let area = name_area(&installed.formula, &self.tab_names()).ok_or_else(|| {
            format!("the name '{canonical}' is not a single rectangular reference")
        })?;
        Ok((canonical.clone(), area))
    }

    /// Whether every cell of `area` is an editable input: none holds a
    /// formula or a value spilled from an array formula.
    fn writable(&self, area: &Area) -> bool {
        let Ok(ws) = self.model.workbook.worksheet(area.sheet) else {
            return false;
        };
        let derived = |cell: &Cell| cell.has_formula() || matches!(cell, Cell::SpillCell { .. });
        if area.is_cell() {
            return !ws.cell(area.top, area.left).is_some_and(|c| derived(&c));
        }
        !ws.sheet_data
            .cells()
            .any(|(r, c, cell)| area.contains(r, c) && derived(&cell))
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
            let Ok((label, area)) = self.named_area(name) else {
                continue;
            };
            if !area.is_cell() || !self.writable(&area) {
                continue;
            }
            named.push(Entry {
                label,
                sheet_id: self.ids[area.sheet as usize],
                row: area.top,
                col: area.left,
            });
        }
        let places: BTreeSet<(u32, i32, i32)> =
            named.iter().map(|e| (e.sheet_id, e.row, e.col)).collect();
        params.retain(|e| !places.contains(&(e.sheet_id, e.row, e.col)));
        let names: BTreeSet<Entry> = named.iter().cloned().collect();
        params.extend(named);
        for index in 0..scan.sheets.len() {
            let routes = scan.fallback(index, &tables, &params, &kpis, &names);
            tables.extend(routes);
        }
        let tab = |id: u32| self.ids.iter().position(|x| *x == id).unwrap_or(usize::MAX);
        let order = |e: &Entry| (tab(e.sheet_id), e.row, e.col, e.label.clone());
        params.sort_by_key(order);
        params.dedup();
        kpis.sort_by_key(order);
        kpis.dedup();
        disambiguate(&mut params, &names);
        disambiguate(&mut kpis, &names);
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
    /// compact JSON object, or `Err` when the complete catalogue does not
    /// provably fit `token_budget` o200k_base tokens. Read-only, apart from
    /// remembering the handles of the last successful description for later
    /// patches.
    ///
    /// An o200k_base token spans at least one UTF-8 byte, so a text no longer
    /// in bytes than the budget always fits. A longer one is counted exactly
    /// and refused as `{"code":"BudgetExceeded","budget","required"}` with
    /// `required` its exact token count. A build without `exact_tokens` has
    /// no tokenizer: it refuses a longer text as
    /// `{"code":"BudgetUnverified","budget","upper_bound_bytes"}`. Either
    /// refusal keeps the previous handles. `usize::MAX` is unbounded.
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
        if text.len() > token_budget {
            #[cfg(feature = "exact_tokens")]
            {
                let required = count_tokens(&text);
                if required > token_budget {
                    return Err(serde_json::json!({
                        "code": "BudgetExceeded",
                        "budget": token_budget,
                        "required": required,
                    })
                    .to_string());
                }
            }
            #[cfg(not(feature = "exact_tokens"))]
            return Err(serde_json::json!({
                "code": "BudgetUnverified",
                "budget": token_budget,
                "upper_bound_bytes": text.len(),
            })
            .to_string());
        }
        *self.handles.lock().unwrap_or_else(|e| e.into_inner()) = Some(Arc::new(catalogue));
        Ok(text)
    }

    /// Applies scalar-parameter (`p`) and fixed named-range (`n`) writes as
    /// one M2 batch, resolved against the last successful
    /// [`Workbook::describe_model`], and returns only the scoped diff of moved
    /// outputs. Only the schema and a unique `p` grant a write: a `t` or `k`
    /// handle is read-only and rejects the whole batch as `UndeclaredExtent`.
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
        let handles =
            handles.ok_or("no successful description: describe the workbook before patching it")?;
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
                ("t" | "k", _) => return Err(undeclared(i, kind)),
                ("p", 4) => {
                    let (Some(sheet), Some(label), Some(input)) = (text(1), text(2), text(3))
                    else {
                        return Err(fail("expected [\"p\",sheet_name,label,input]"));
                    };
                    let ids: Vec<u32> = handles
                        .sheets
                        .iter()
                        .filter(|(_, name)| name == sheet)
                        .map(|(id, _)| *id)
                        .collect();
                    let mut found = handles
                        .params
                        .iter()
                        .filter(|e| e.label == label && ids.contains(&e.sheet_id));
                    let (Some(e), None) = (found.next(), found.next()) else {
                        return Err(fail("no unique parameter with that sheet and label"));
                    };
                    (e.sheet_id, e.row, e.col, input)
                }
                ("n", 5) => {
                    let (Some(name), Some(dr), Some(dc), Some(input)) =
                        (text(1), index(2), index(3), text(4))
                    else {
                        return Err(fail("expected [\"n\",name,row_offset,col_offset,input]"));
                    };
                    let (_, area) = self.named_area(name).map_err(|e| fail(&e))?;
                    if dr > (area.bottom - area.top) as u64 || dc > (area.right - area.left) as u64
                    {
                        return Err(fail("offset outside the named range"));
                    }
                    (
                        self.ids[area.sheet as usize],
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
    /// of its cells holds a formula or a spilled value. Missing or ambiguous
    /// bindings, and names that compute rather than denote one rectangle,
    /// fail closed.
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
                let (canonical, area) = self.named_area(name)?;
                let writable = self.writable(&area);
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

/// The typed rejection of a write through a read-only `t` or `k` handle.
fn undeclared(op: usize, kind: &str) -> String {
    serde_json::json!({
        "code": "UndeclaredExtent",
        "op": op,
        "kind": kind,
        "hint": "t and k handles are read-only and grant no write. Install a fixed named range \
                 for the cells in with_schema, describe again, and write them with \
                 [\"n\",name,row_offset,col_offset,input]; a single labelled input can use p.",
    })
    .to_string()
}

/// The semantic projection of one committed M2 batch.
fn scoped_diff(diff: &MutationDiff, kpis: &[Entry]) -> Result<String, String> {
    // Every published handle of a cell receives its endpoints.
    let mut index: HashMap<(u32, i32, i32), Vec<usize>> = HashMap::new();
    for (i, e) in kpis.iter().enumerate() {
        index.entry((e.sheet_id, e.row, e.col)).or_default().push(i);
    }
    let mut moved: Vec<(usize, &CellValue, &CellValue)> = Vec::new();
    let mut other = Sha256::new();
    let mut count = 0usize;
    for change in &diff.recomputed_dependents {
        match index.get(&(change.sheet_id, change.row, change.col)) {
            Some(ids) => moved.extend(ids.iter().map(|i| (*i, &change.before, &change.after))),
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
            ("Quantities".to_string(), "Sheet1!$B$2:$B$6".to_string()),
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
        let refused: Value = serde_json::from_str(&book.describe_model(1).unwrap_err()).unwrap();
        #[cfg(feature = "exact_tokens")]
        {
            assert_eq!(refused["code"], "BudgetExceeded");
            assert_eq!(refused["required"], count_tokens(&text));
        }
        #[cfg(not(feature = "exact_tokens"))]
        {
            assert_eq!(refused["code"], "BudgetUnverified");
            assert_eq!(refused["upper_bound_bytes"], text.len());
        }
        assert_eq!(refused["budget"], 1);
        assert_eq!(book.describe_model(1500).unwrap(), text);
    }

    #[cfg(not(feature = "exact_tokens"))]
    #[test]
    fn describe_without_a_tokenizer_admits_only_by_byte_bound() {
        let book = book();
        let text = book.describe_model(usize::MAX).unwrap();
        assert_eq!(book.describe_model(text.len()).unwrap(), text);
        let refused: Value =
            serde_json::from_str(&book.describe_model(text.len() - 1).unwrap_err()).unwrap();
        assert_eq!(
            refused,
            serde_json::json!({
                "code": "BudgetUnverified",
                "budget": text.len() - 1,
                "upper_bound_bytes": text.len(),
            })
        );
        assert!(refused.get("required").is_none());
        let before = book.handles.lock().unwrap().clone().unwrap();
        assert!(book.describe_model(1).is_err());
        let after = book.handles.lock().unwrap().clone().unwrap();
        assert!(Arc::ptr_eq(&before, &after));
    }

    #[test]
    fn patches_resolve_atomically_and_scope_the_diff() {
        let mut book = book();
        for early in [
            r#"[["p","Inputs","Rate","1"]]"#,
            r#"[["n","Rate",0,0,"1"]]"#,
            "[]",
        ] {
            assert!(book.apply_semantic_patch(early, 0, 1).is_err(), "{early}");
        }
        assert!(book.describe_model(1).is_err());
        assert!(book.apply_semantic_patch("[]", 0, 1).is_err());
        book.describe_model(1500).unwrap();
        assert_eq!(
            book.apply_semantic_patch("[]", 0, 1).unwrap(),
            r#"{"tx":2,"k":[[],""],"other":[0,"47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="]}"#
        );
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
        // Table and KPI handles are read routes: an otherwise valid write
        // through one rejects the whole batch, typed, without a transaction.
        for denied in [
            r#"[["p","Inputs","Rate","2"],["t",0,"Qty",0,"=1/0"]]"#,
            r#"[["k","Report","Scaled","2"]]"#,
        ] {
            let error: Value =
                serde_json::from_str(&book.apply_semantic_patch(denied, 0, 1).unwrap_err())
                    .unwrap();
            assert_eq!(error["code"], "UndeclaredExtent", "{denied}");
            assert!(error["hint"].as_str().unwrap().contains("with_schema"));
        }
        assert_eq!(book.cell_input(40, 5, 3).unwrap().as_deref(), Some("1"));
        assert_eq!(book.cell_input(1, 2, 2).unwrap().as_deref(), Some("4"));
        let text = book
            .apply_semantic_patch(r#"[["n","Quantities",0,0,"=1/0"]]"#, 0, 1)
            .unwrap();
        let diff: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(diff["tx"], 4);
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
    fn names_denote_rectangles_only_as_ironcalc_parses_them() {
        let sheets: Vec<String> = ["Sheet1", "Drivers", "My 'x'", "D", "1+Sheet1"]
            .iter()
            .map(|s| s.to_string())
            .collect();
        let area = |sheet, top, left, bottom, right| Area {
            sheet,
            top,
            left,
            bottom,
            right,
        };
        for (formula, want) in [
            ("Drivers!$B$4", area(1, 4, 2, 4, 2)),
            ("drivers!B4", area(1, 4, 2, 4, 2)),
            ("'My ''x'''!B7:$A$6", area(2, 6, 1, 7, 2)),
            ("='My ''x'''!$B$7:$A$6", area(2, 6, 1, 7, 2)),
            ("(Sheet1!$B$2:$C$3)", area(0, 2, 2, 3, 3)),
            ("= Sheet1!$B$2:$C$3", area(0, 2, 2, 3, 3)),
            ("'1+Sheet1'!$B$2", area(4, 2, 2, 2, 2)),
            ("D!$B:$C", area(3, 1, 2, crate::LAST_ROW, 3)),
            ("D!$4:$5", area(3, 4, 1, 5, crate::LAST_COLUMN)),
        ] {
            assert_eq!(name_area(formula, &sheets), Some(want), "{formula}");
        }
        for computed in [
            "1+Sheet1!$B$2",
            "B4",
            "=$B$4",
            "=Drivers!B4",
            "Nowhere!$B$4",
            "0.5",
            "Drivers!$A$1,Drivers!$B$2",
            "=SUM(Drivers!$A$1:$A$3)",
            "=OFFSET(Drivers!$A$1,1,1)",
            "Sheet1!$B$2+0",
        ] {
            assert_eq!(name_area(computed, &sheets), None, "{computed}");
        }
    }

    #[test]
    fn captions_corners_gaps_spills_and_word_lines_shape_tables() {
        let sheets = [(1, "Sheet1".to_string()), (5, "Data".to_string())];
        let names = [("Units".to_string(), "Data!$K$2".to_string())];
        let mut book = Workbook::with_schema(&sheets, &names).unwrap();
        let mut cells: Vec<(u32, i32, i32, String)> = vec![
            (5, 1, 1, "Receipts".into()),
            (5, 1, 3, "Refunds".into()),
            (5, 2, 1, "Receipt".into()),
            (5, 2, 2, "Received".into()),
            (5, 2, 3, "Refund".into()),
            (5, 2, 4, "Returned".into()),
            (5, 2, 11, "4".into()),
        ];
        for i in 1..=4 {
            cells.push((5, 2 + i, 1, format!("RC-{i}")));
            cells.push((5, 2 + i, 2, format!("{}", i * 3)));
            if i <= 2 {
                cells.push((5, 2 + i, 3, format!("RF-{i}")));
                cells.push((5, 2 + i, 4, format!("{}", i * 5)));
            }
        }
        // Touches the receipts register at one corner only.
        cells.push((5, 7, 3, "Batch".into()));
        cells.push((5, 7, 4, "=\"FY \"&2028".into()));
        cells.push((5, 8, 3, "B-1".into()));
        cells.push((5, 8, 4, "=SEQUENCE(Units)".into()));
        // A statement whose total sits three blank rows down.
        for (r, row) in [
            ["Account", "Opening", "Closing"],
            ["Cash", "10", "=B21*2"],
            ["Land", "20", "=B22*2"],
        ]
        .iter()
        .enumerate()
        {
            for (c, text) in row.iter().enumerate() {
                cells.push((1, 20 + r as i32, 1 + c as i32, text.to_string()));
            }
        }
        cells.push((1, 26, 1, "Total assets".into()));
        cells.push((1, 26, 2, "=SUM(B21:B22)".into()));
        cells.push((1, 26, 3, "=SUM(C21:C22)".into()));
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
                [1, 20, 1, 26, ["Account", "Opening", "Closing"]],
                [5, 2, 1, 6, ["Receipt", "Received"]],
                [5, 2, 3, 4, ["Refund", "Returned"]],
                [5, 7, 3, 11, ["Batch", "=\"FY \"&2028"]]
            ])
        );
        assert_eq!(
            digest["p"],
            serde_json::json!([
                ["Cash / Opening", 1, 21, 2],
                ["Land / Opening", 1, 22, 2],
                ["Units", 5, 2, 11]
            ])
        );
        assert_eq!(
            digest["k"],
            serde_json::json!([
                ["Cash / Closing", 1, 21, 3],
                ["Land / Closing", 1, 22, 3],
                ["Total assets / Opening", 1, 26, 2],
                ["Total assets / Closing", 1, 26, 3]
            ])
        );
        assert_eq!(
            digest["f"],
            serde_json::json!([
                [1, 21, 3, 22, 3, "=B21*2"],
                [1, 26, 2, 26, 3, "=SUM(B21:B22)"]
            ])
        );
    }

    fn load(
        sheets: &[(u32, String)],
        names: &[(String, String)],
        cells: &[(u32, i32, i32, &str)],
    ) -> Workbook {
        let mut book = Workbook::with_schema(sheets, names).unwrap();
        let ops = cells
            .iter()
            .map(|&(sheet_id, row, col, input)| Edit::Set {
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
    fn fail_safe_extents_lines_and_computed_ticks() {
        let sheets = [(1, "Sheet1".to_string()), (7, "Data".to_string())];
        let mut cells: Vec<(u32, i32, i32, &str)> = vec![
            // A one-record ledger with a footnote two rows below it.
            (7, 2, 1, "Receipt number"),
            (7, 2, 2, "Pallet count"),
            (7, 3, 1, "RC-802"),
            (7, 3, 2, "14"),
            (7, 5, 1, "Note: pallet counts exclude empty containers."),
            // A statement with a digit in one line.
            (7, 2, 5, "Account"),
            (7, 2, 6, "Opening"),
            (7, 2, 7, "Closing"),
            (7, 3, 5, "Cash"),
            (7, 3, 6, "40"),
            (7, 3, 7, "=F3*2"),
            (7, 4, 5, "IFRS 16 lease liability"),
            (7, 4, 6, "70"),
            (7, 4, 7, "=F4*2"),
            // A computed year tick over authored records.
            (7, 10, 1, "SKU"),
            (7, 10, 2, "2027"),
            (7, 10, 3, "=B10+1"),
            (7, 11, 1, "Lot-144"),
            (7, 11, 2, "2"),
            (7, 11, 3, "3"),
            // A calculated ledger whose plain customer names repeat.
            (7, 20, 1, "Bill to"),
            (7, 20, 2, "Ticket number"),
            (7, 20, 3, "Crates"),
            (7, 20, 4, "Extended freight"),
            // A header-less panel of results stays a panel.
            (1, 2, 2, "Gross billings"),
            (1, 2, 3, "=Data!F3*3"),
            (1, 3, 2, "Net cash"),
            (1, 3, 3, "=Data!F4-1"),
            // A constant result over an input is a panel, not a field row.
            (1, 6, 2, "Units"),
            (1, 6, 3, "=2*3"),
            (1, 7, 2, "Tax rate"),
            (1, 7, 3, "0.25"),
        ];
        let rows: Vec<(i32, String, String)> = (21..=24)
            .map(|r| (r, format!("{}", 6000 + r), format!("=C{r}*3")))
            .collect();
        for (r, ticket, freight) in &rows {
            let customer = if *r < 23 {
                "Orchid Mills"
            } else {
                "Mesa Ceramics"
            };
            cells.extend([
                (7, *r, 1, customer),
                (7, *r, 2, ticket.as_str()),
                (7, *r, 3, "5"),
                (7, *r, 4, freight.as_str()),
            ]);
        }
        let names = [
            ("Lots".to_string(), "Data!$A$11:$C$11".to_string()),
            ("Customers".to_string(), "Data!$A$21:$A$24".to_string()),
        ];
        let mut book = load(&sheets, &names, &cells);
        let digest: Value = serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap();
        // The constant over an input may also be a field row: both readings
        // are kept, so the result and the input keep their labels.
        assert_eq!(
            digest["t"],
            serde_json::json!([
                [1, 6, 2, 7, ["Units", "=2*3"]],
                [7, 2, 1, 3, ["Receipt number", "Pallet count"]],
                [7, 2, 5, 4, ["Account", "Opening", "Closing"]],
                [7, 10, 1, 11, ["SKU", "2027", "=B10+1"]],
                [
                    7,
                    20,
                    1,
                    24,
                    ["Bill to", "Ticket number", "Crates", "Extended freight"]
                ]
            ])
        );
        assert_eq!(
            digest["p"],
            serde_json::json!([
                ["Tax rate", 1, 7, 3],
                ["Cash / Opening", 7, 3, 6],
                ["IFRS 16 lease liability / Opening", 7, 4, 6]
            ])
        );
        assert_eq!(
            digest["k"],
            serde_json::json!([
                ["Gross billings", 1, 2, 3],
                ["Net cash", 1, 3, 3],
                ["Units", 1, 6, 3],
                ["Cash / Closing", 7, 3, 7],
                ["IFRS 16 lease liability / Closing", 7, 4, 7]
            ])
        );
        assert_eq!(
            digest["f"],
            serde_json::json!([[7, 3, 7, 4, 7, "=F3*2"], [7, 21, 4, 24, 4, "=C21*3"]])
        );
        let note = book.cell_input(7, 5, 1).unwrap();
        for outside in [
            r#"[["t",1,"Receipt number",0,"RC-1"],["t",1,"Receipt number",2,"RC-999999"]]"#,
            r#"[["t",1,"Receipt number",1,"RC-999999"]]"#,
            r#"[["t",1,"Receipt number",0,"RC-1"]]"#,
            r#"[["p","Data","Cash / Opening","41"],["t",3,"=B10+1",0,"4"]]"#,
            r#"[["n","Lots",1,0,"4"]]"#,
            r#"[["n","Customers",0,1,"Redwood Tea"]]"#,
        ] {
            assert!(
                book.apply_semantic_patch(outside, 0, 1).is_err(),
                "{outside}"
            );
        }
        assert_eq!(book.cell_input(7, 5, 1).unwrap(), note);
        assert_eq!(book.cell_input(7, 3, 1).unwrap().as_deref(), Some("RC-802"));
        assert_eq!(book.cell_input(7, 3, 6).unwrap().as_deref(), Some("40"));
        book.apply_semantic_patch(
            r#"[["p","Data","Cash / Opening","41"],["n","Lots",0,2,"4"],["n","Customers",3,0,"Redwood Tea"]]"#,
            0,
            1,
        )
        .unwrap();
        assert_eq!(book.cell_input(7, 3, 6).unwrap().as_deref(), Some("41"));
        assert_eq!(book.cell_input(7, 11, 3).unwrap().as_deref(), Some("4"));
        assert_eq!(
            book.cell_input(7, 24, 1).unwrap().as_deref(),
            Some("Redwood Tea")
        );
    }

    #[test]
    fn round_three_fields_keep_their_authored_labels() {
        let sheets = [(1, "Sheet1".to_string()), (4, "Leases".to_string())];
        let names = [
            ("ReceiptRows".to_string(), "Leases!$A$31:$B$31".to_string()),
            ("RetentionYears".to_string(), "Leases!$B$33".to_string()),
        ];
        let mut cells: Vec<(u32, i32, i32, String)> = vec![
            // A calculated year tick over calculated rents.
            (4, 2, 1, "Lease ID".into()),
            (4, 2, 2, "2022".into()),
            (4, 2, 3, "=B2+1".into()),
            (4, 3, 1, "LC-3901".into()),
            (4, 3, 2, "1201".into()),
            (4, 3, 3, "=B3+250".into()),
            // A heading that reads the clock.
            (4, 6, 1, "Lease ID".into()),
            (4, 6, 2, "=YEAR(TODAY())".into()),
            (4, 7, 1, "LC-3902".into()),
            (4, 7, 2, "1451".into()),
            // A total above the field row of a one-record register.
            (4, 10, 1, "Total freight".into()),
            (4, 10, 4, "=SUM(D12:D12)".into()),
            (4, 11, 1, "Waybill".into()),
            (4, 11, 2, "Pallets".into()),
            (4, 11, 3, "Unit rate".into()),
            (4, 11, 4, "Billed charge".into()),
            (4, 12, 1, "AWB-2734".into()),
            (4, 12, 2, "7".into()),
            (4, 12, 3, "54".into()),
            (4, 12, 4, "=B12*C12".into()),
            // A sparse all-text field row over text records.
            (4, 20, 1, "Requester".into()),
            (4, 20, 3, "Reviewer".into()),
            (4, 21, 1, "Noor".into()),
            (4, 21, 2, "Seaport".into()),
            (4, 21, 3, "Amira".into()),
            (4, 22, 1, "Sasha".into()),
            (4, 22, 2, "Airport".into()),
            (4, 22, 3, "Margot".into()),
            // A receipt register, a gap, then a separately named setting.
            (4, 30, 1, "Receipt number".into()),
            (4, 30, 2, "Pallet count".into()),
            (4, 31, 1, "RC-4301".into()),
            (4, 31, 2, "3".into()),
            (
                4,
                33,
                1,
                "Footnote: retain signed receipts for this many years".into(),
            ),
            (4, 33, 2, "7".into()),
            // Paired label/value panels.
            (1, 2, 1, "Gross billings".into()),
            (1, 2, 2, "=Leases!B3*2".into()),
            (1, 2, 3, "Net cash".into()),
            (1, 2, 4, "=Leases!B3-1".into()),
            // Repeated labels on one sheet.
            (1, 5, 1, "Net".into()),
            (1, 5, 2, "=1".into()),
            (1, 8, 1, "Net".into()),
            (1, 8, 2, "=2".into()),
        ];
        // A monthly roll copied across every line: a ledger, not KPI sugar.
        for (i, line) in ["Cash", "Land", "Debt"].iter().enumerate() {
            let r = 40 + i as i32;
            cells.push((1, r, 1, line.to_string()));
            cells.push((1, r, 2, "100".into()));
            for c in 3..=5 {
                cells.push((1, r, c, format!("={}{r}+1", column_letters(c - 1))));
            }
        }
        for (c, head) in ["Account", "Jan", "Feb", "Mar", "Apr"].iter().enumerate() {
            cells.push((1, 39, c as i32 + 1, head.to_string()));
        }
        let cells: Vec<(u32, i32, i32, &str)> = cells
            .iter()
            .map(|(s, r, c, x)| (*s, *r, *c, x.as_str()))
            .collect();
        let mut book = load(&sheets, &names, &cells);
        let digest: Value = serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap();
        assert_eq!(
            digest["t"],
            serde_json::json!([
                [1, 39, 1, 42, ["Account", "Jan", "Feb", "Mar", "Apr"]],
                [4, 2, 1, 3, ["Lease ID", "2022", "=B2+1"]],
                [4, 6, 1, 7, ["Lease ID", "=YEAR(TODAY())"]],
                [
                    4,
                    11,
                    1,
                    12,
                    ["Waybill", "Pallets", "Unit rate", "Billed charge"]
                ],
                [4, 20, 1, 22, ["Requester", "", "Reviewer"]],
                [4, 30, 1, 31, ["Receipt number", "Pallet count"]]
            ])
        );
        assert_eq!(
            digest["k"],
            serde_json::json!([
                ["Gross billings", 1, 2, 2],
                ["Net cash", 1, 2, 4],
                ["Net @B5", 1, 5, 2],
                ["Net @B8", 1, 8, 2],
                ["LC-3901 / =B2+1", 4, 3, 3],
                ["Lease ID", 4, 6, 2],
                ["Total freight", 4, 10, 4],
                ["AWB-2734 / Billed charge", 4, 12, 4]
            ])
        );
        assert_eq!(
            digest["p"],
            serde_json::json!([
                ["LC-3901 / 2022", 4, 3, 2],
                ["LC-3902", 4, 7, 2],
                ["AWB-2734 / Pallets", 4, 12, 2],
                ["AWB-2734 / Unit rate", 4, 12, 3],
                ["RetentionYears", 4, 33, 2]
            ])
        );
        // Only the schema grants the receipt; the inferred last row does not.
        let receipts = r#"[["t",5,"Pallet count",0,"8"]]"#;
        let error: Value =
            serde_json::from_str(&book.apply_semantic_patch(receipts, 0, 1).unwrap_err()).unwrap();
        assert_eq!(error["code"], "UndeclaredExtent");
        assert!(book.resolve_binding(r#"["k",1,"Net"]"#).is_err());
        book.apply_semantic_patch(r#"[["n","ReceiptRows",0,1,"8"]]"#, 0, 1)
            .unwrap();
        assert_eq!(book.cell_input(4, 31, 2).unwrap().as_deref(), Some("8"));
        assert_eq!(book.cell_input(4, 33, 2).unwrap().as_deref(), Some("7"));
    }

    #[test]
    fn an_unrecognized_title_row_over_many_records_still_yields_a_table() {
        let sheets = [(1, "Sheet1".to_string())];
        let names = [("StartYear".to_string(), "Sheet1!$H$1".to_string())];
        let mut cells: Vec<(u32, i32, i32, String)> = vec![
            (1, 1, 8, "2027".into()),
            (1, 3, 1, "SKU".into()),
            (1, 3, 2, "=StartYear".into()),
            (1, 3, 3, "=StartYear+1".into()),
        ];
        for r in 4..=103 {
            cells.push((1, r, 1, format!("Lot-{r}")));
            cells.push((1, r, 2, format!("{}", r % 7)));
            cells.push((1, r, 3, format!("{}", r % 5)));
        }
        let cells: Vec<(u32, i32, i32, &str)> = cells
            .iter()
            .map(|(s, r, c, x)| (*s, *r, *c, x.as_str()))
            .collect();
        let book = load(&sheets, &names, &cells);
        let digest: Value = serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap();
        assert_eq!(
            digest["t"],
            serde_json::json!([[1, 3, 1, 103, ["SKU", "=StartYear", "=StartYear+1"]]])
        );
        assert_eq!(digest["p"], serde_json::json!([["StartYear", 1, 1, 8]]));
        assert_eq!(digest["k"], serde_json::json!([]));
    }

    #[test]
    fn installed_names_with_redundant_parentheses_are_fixed() {
        let sheets = [(1, "Sheet1".to_string()), (2, "North".to_string())];
        let names = [
            ("Driver".to_string(), "(North!$B2)".to_string()),
            ("Window".to_string(), "(North!B2:D3)".to_string()),
            ("Caller".to_string(), "=North!B2".to_string()),
            ("Sum".to_string(), "1+North!$B$2".to_string()),
        ];
        let mut book = load(&sheets, &names, &[(2, 2, 2, "23"), (1, 9, 10, "=Driver")]);
        let digest: Value = serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap();
        assert_eq!(digest["p"], serde_json::json!([["Driver", 2, 2, 2]]));
        assert_eq!(
            book.resolve_binding(r#"["n","Window"]"#).unwrap(),
            r#"["n","Window",2,3,true]"#
        );
        assert!(book.resolve_binding(r#"["n","Caller"]"#).is_err());
        assert!(book.resolve_binding(r#"["n","Sum"]"#).is_err());
        book.apply_semantic_patch(r#"[["n","Window",1,2,"9"],["n","Driver",0,0,"123"]]"#, 0, 1)
            .unwrap();
        assert_eq!(book.cell_input(2, 3, 4).unwrap().as_deref(), Some("9"));
        assert_eq!(book.cell_input(2, 2, 2).unwrap().as_deref(), Some("123"));
        assert!(book
            .apply_semantic_patch(r#"[["n","Window",2,0,"1"]]"#, 0, 1)
            .is_err());
    }

    #[test]
    fn a_ring_around_a_literal_centre_is_tiled_completely() {
        let mut ring: BTreeSet<(i32, i32)> =
            (4..=6).flat_map(|r| (2..=4).map(move |c| (r, c))).collect();
        ring.remove(&(5, 3));
        let rects = tile(&ring);
        assert_eq!(rects.len(), 4, "{rects:?}");
        let mut covered = BTreeSet::new();
        for &(t, l, b, r) in &rects {
            assert!((t, l) != (b, r), "{rects:?}");
            for row in t..=b {
                for col in l..=r {
                    assert!(ring.contains(&(row, col)) && covered.insert((row, col)));
                }
            }
        }
        assert_eq!(covered, ring);
        // A T cannot be tiled without a singleton; the fewest are left.
        let tee: BTreeSet<(i32, i32)> = [(1, 1), (1, 2), (1, 3), (2, 2)].into_iter().collect();
        assert_eq!(tile(&tee).len(), 2);
    }

    #[test]
    fn tilings_avoid_stranding_a_copied_cell() {
        let mut grid: BTreeSet<(i32, i32)> =
            (1..=6).flat_map(|r| (1..=8).map(move |c| (r, c))).collect();
        grid.remove(&(5, 4));
        let rects = tile(&grid);
        let mut covered = BTreeSet::new();
        for &(t, l, b, r) in &rects {
            assert!((t, l) != (b, r), "{rects:?}");
            for row in t..=b {
                for col in l..=r {
                    assert!(grid.contains(&(row, col)) && covered.insert((row, col)));
                }
            }
        }
        assert_eq!(covered, grid);
        let column: BTreeSet<(i32, i32)> = (3..=9).map(|r| (r, 2)).collect();
        assert_eq!(tile(&column), vec![(3, 2, 9, 2)]);
    }

    #[test]
    fn round_four_fields_keep_routes_keys_and_subscribers() {
        let sheets = [(1, "Sheet1".to_string())];
        let digest = |book: &Workbook| -> Value {
            serde_json::from_str(&book.describe_model(1500).unwrap()).unwrap()
        };
        // A two-cell column is a one-column table.
        let book = load(&sheets, &[], &[(1, 3, 2, "Cycle count"), (1, 4, 2, "17")]);
        assert_eq!(
            digest(&book)["t"],
            serde_json::json!([[1, 3, 2, 4, ["Cycle count"]]])
        );
        // A heading that refers to one named cell titles the rate column.
        let names = [("RateYear".to_string(), "Sheet1!$B$2".to_string())];
        for year in ["=RateYear", "=Sheet1!$B$2", "=YEAR(TODAY())"] {
            let book = load(
                &sheets,
                &names,
                &[
                    (1, 2, 1, "Rate year"),
                    (1, 2, 2, "2023"),
                    (1, 5, 3, "Service"),
                    (1, 5, 4, year),
                    (1, 6, 3, "Site visit"),
                    (1, 6, 4, "=47.25*2"),
                ],
            );
            let tables = digest(&book)["t"].clone();
            assert!(
                tables.as_array().unwrap().contains(&serde_json::json!([
                    1,
                    5,
                    3,
                    6,
                    ["Service", year]
                ])),
                "{year}: {tables}"
            );
        }
        // A total directly above a field row is a line of its own.
        let book = load(
            &sheets,
            &[],
            &[
                (1, 2, 1, "Total hours"),
                (1, 2, 2, "=SUM(B4:B4)"),
                (1, 3, 1, "Worker"),
                (1, 3, 2, "Hours worked"),
                (1, 4, 1, "M. Ortiz"),
                (1, 4, 2, "7.25"),
            ],
        );
        let shift = digest(&book);
        assert_eq!(
            shift["t"],
            serde_json::json!([[1, 3, 1, 4, ["Worker", "Hours worked"]]])
        );
        assert_eq!(shift["k"], serde_json::json!([["Total hours", 1, 2, 2]]));
        // Generated keys never collide with an authored label that looks like one.
        let mut book = load(
            &sheets,
            &[],
            &[
                (1, 4, 1, "Net"),
                (1, 4, 2, "14"),
                (1, 8, 1, "Net"),
                (1, 8, 2, "18"),
                (1, 12, 1, "Net @B4"),
                (1, 12, 2, "22"),
            ],
        );
        assert_eq!(
            digest(&book)["p"],
            serde_json::json!([
                ["Net @B4", 1, 4, 2],
                ["Net @B8", 1, 8, 2],
                ["Net @B4 @B12", 1, 12, 2]
            ])
        );
        book.apply_semantic_patch(r#"[["p","Sheet1","Net @B4 @B12","32"]]"#, 0, 1)
            .unwrap();
        assert_eq!(book.cell_input(1, 12, 2).unwrap().as_deref(), Some("32"));
        assert_eq!(book.cell_input(1, 4, 2).unwrap().as_deref(), Some("14"));
        let mut keys = BTreeSet::new();
        let mut entries = vec![
            Entry {
                label: "Net".into(),
                sheet_id: 1,
                row: 4,
                col: 2,
            },
            Entry {
                label: "Net".into(),
                sheet_id: 1,
                row: 8,
                col: 2,
            },
            Entry {
                label: "Net @B4".into(),
                sheet_id: 1,
                row: 12,
                col: 2,
            },
            Entry {
                label: "Net @B4 @B12".into(),
                sheet_id: 1,
                row: 20,
                col: 2,
            },
            Entry {
                label: "Net @B12".into(),
                sheet_id: 1,
                row: 30,
                col: 2,
            },
        ];
        disambiguate(&mut entries, &BTreeSet::new());
        for e in &entries {
            assert!(keys.insert(e.label.clone()), "{entries:?}");
        }
        // Every published handle of a moved cell receives its endpoints.
        let names = [("Opening".to_string(), "Sheet1!$B$2".to_string())];
        let mut book = load(
            &sheets,
            &names,
            &[
                (1, 1, 1, "Account"),
                (1, 1, 2, "=2026+1"),
                (1, 2, 1, "Opening balance"),
                (1, 2, 2, "10.1"),
                (1, 3, 1, "Cash"),
                (1, 3, 2, "=Opening*3"),
            ],
        );
        let fiscal = digest(&book);
        let handles: Vec<usize> = fiscal["k"]
            .as_array()
            .unwrap()
            .iter()
            .enumerate()
            .filter(|(_, k)| k[1] == 1 && k[2] == 3 && k[3] == 2)
            .map(|(i, _)| i)
            .collect();
        assert!(handles.len() >= 2, "{fiscal}");
        let wire = book
            .apply_semantic_patch(r#"[["n","Opening",0,0,"20.2"]]"#, 0, 1)
            .unwrap();
        let diff: Value = serde_json::from_str(&wire).unwrap();
        assert_eq!(diff["k"][0], serde_json::json!(handles));
        assert_eq!(diff["other"][0], 0);
    }
}
