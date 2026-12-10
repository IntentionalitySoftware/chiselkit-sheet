//! Which formulas a batch affects, and whether it may be evaluated by a full
//! pass instead (docs/contracts/m2.md, "Which cells does a batch affect?").
//!
//! Everything here is decided before the batch is evaluated, from the
//! committed state (inputs, values, spill owners) and the batch's operations:
//!
//! * the *static graph* of every formula: each cell and range it names, in
//!   every argument (also the arm an `IF` does not take), the target of an
//!   `INDIRECT` or `OFFSET` whose selector is a constant, and the cells
//!   `SUMIFS` and its kin read beside a criteria range; plus the *selected*
//!   part of it, what a constant `IF` test or an `IFERROR` leaves live;
//! * the *spill layout*: the rectangle each dynamic array wants, projected
//!   from the shape its formula asks for, and what obstructs it;
//! * the *affected* cells: the edited ones, those a changed clock or seed,
//!   a new sheet or a pending spill conflict reaches, and everything that
//!   reads them, transitively.
//!
//! A full pass is allowed when the affected cells touch a cycle of the old
//! or the new static graph or a `#CIRC!` value (`cycle`), or an affected
//! array changes its footprint (`spill_shape_change`) or competes with
//! another for cells (`spill_overlap`). Otherwise the affected formulas are
//! the whole of the work.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use engine_base::chisel::Expr;
use engine_base::Model;

use crate::graph::{components, Graph, Key, RectIndex};
use crate::CellValue;

const LAST_ROW: i32 = 1_048_576;
const LAST_COLUMN: i32 = 16_384;
/// Rectangles up to this many cells are walked cell by cell.
const ENUMERABLE: i64 = 1 << 16;

/// `(sheet, first row, first column, last row, last column)`.
type Rect = (u32, i32, i32, i32, i32);

fn span(sheet: u32, a: (i32, i32), b: (i32, i32)) -> Rect {
    (
        sheet,
        a.0.min(b.0),
        a.1.min(b.1),
        a.0.max(b.0),
        a.1.max(b.1),
    )
}

fn inside(r: &Rect, p: Key) -> bool {
    p.0 == r.0 && (r.1..=r.3).contains(&p.1) && (r.2..=r.4).contains(&p.2)
}

fn size(r: &Rect) -> i64 {
    (r.3 - r.1 + 1) as i64 * (r.4 - r.2 + 1) as i64
}

fn meet(a: &Rect, b: &Rect) -> Option<Rect> {
    let r = (a.0, a.1.max(b.1), a.2.max(b.2), a.3.min(b.3), a.4.min(b.4));
    (a.0 == b.0 && r.1 <= r.3 && r.2 <= r.4).then_some(r)
}

fn cells(r: Rect) -> impl Iterator<Item = Key> {
    (r.1..=r.3).flat_map(move |row| (r.2..=r.4).map(move |column| (r.0, row, column)))
}

/// Whether `a` and `b` share a cell other than those in `except`.
fn rects_meet(a: &Rect, b: &Rect, except: &[Key]) -> bool {
    match meet(a, b) {
        Some(m) => size(&m) > except.iter().filter(|p| inside(&m, **p)).count() as i64,
        None => false,
    }
}

/// Whether one of `reads` holds a cell of `area` other than those in `except`.
fn reads_meet(reads: &[Rect], area: &Rect, except: &[Key]) -> bool {
    reads.iter().any(|r| rects_meet(r, area, except))
}

/// A value as the shape expressions compute it, with Python's types: a
/// boolean is also a number.
#[derive(Clone, Debug, PartialEq)]
enum V {
    Num(f64),
    Bool(bool),
    Str(String),
    Unknown,
    Error,
}

impl V {
    fn number(&self) -> Option<f64> {
        match self {
            V::Num(n) => Some(*n),
            V::Bool(b) => Some(*b as u8 as f64),
            _ => None,
        }
    }

    fn truthy(&self) -> bool {
        match self {
            V::Num(n) => *n != 0.0,
            V::Bool(b) => *b,
            V::Str(s) => !s.is_empty(),
            V::Unknown | V::Error => true,
        }
    }
}

/// A number written as text, read the way Python's `float()` reads it.
fn decimal(text: &str) -> Option<f64> {
    let t = text.trim();
    if t.is_empty() || t.contains('_') {
        return None;
    }
    t.parse::<f64>().ok()
}

/// The value a literal input stands for.
fn literal(raw: &str) -> V {
    if raw.is_empty() {
        return V::Num(0.0);
    }
    if let Some(text) = raw.strip_prefix('\'') {
        return V::Str(text.to_string());
    }
    match raw.to_uppercase().as_str() {
        "TRUE" => return V::Bool(true),
        "FALSE" => return V::Bool(false),
        _ => {}
    }
    decimal(raw).map_or_else(|| V::Str(raw.to_string()), V::Num)
}

/// `[Sheet!]A1`, as INDIRECT reads its text: the sheet name, if any, the
/// row and the column.
fn address(text: &str) -> Option<(Option<String>, i32, i32)> {
    let (sheet, rest) = if let Some(quoted) = text.strip_prefix('\'') {
        let mut name = String::new();
        let mut chars = quoted.char_indices().peekable();
        let mut end = None;
        while let Some((i, c)) = chars.next() {
            if c != '\'' {
                name.push(c);
            } else if matches!(chars.peek(), Some((_, '\''))) {
                chars.next();
                name.push('\'');
            } else {
                end = Some(i + 1);
                break;
            }
        }
        let rest = quoted[end?..].strip_prefix('!')?;
        if name.is_empty() {
            return None;
        }
        (Some(name), rest)
    } else if let Some(i) = text.find('!') {
        let name = &text[..i];
        let mut chars = name.chars();
        let first = chars.next()?;
        if !(first.is_alphabetic() || first == '_')
            || !chars.all(|c| c.is_alphanumeric() || c == '_')
        {
            return None;
        }
        (Some(name.to_string()), &text[i + 1..])
    } else {
        (None, text)
    };
    let rest = rest.strip_prefix('$').unwrap_or(rest);
    let letters = rest.chars().take_while(|c| c.is_ascii_alphabetic()).count();
    if !(1..=3).contains(&letters) {
        return None;
    }
    let (column, rest) = rest.split_at(letters);
    let rest = rest.strip_prefix('$').unwrap_or(rest);
    if !rest.starts_with(|c: char| ('1'..='9').contains(&c))
        || !rest.chars().all(|c| c.is_ascii_digit())
    {
        return None;
    }
    let row: i32 = rest.parse().ok()?;
    let column = column
        .to_ascii_uppercase()
        .bytes()
        .fold(0, |n, b| n * 26 + (b - b'A' + 1) as i32);
    Some((sheet, row, column))
}

/// What a formula reads: cells, and ranges of more than one cell.
#[derive(Clone, Debug, Default, PartialEq)]
struct Deps {
    cells: Vec<Key>,
    areas: Vec<Rect>,
}

impl Deps {
    fn rects(&self) -> impl Iterator<Item = Rect> + '_ {
        self.cells
            .iter()
            .map(|&(s, r, c)| (s, r, c, r, c))
            .chain(self.areas.iter().copied())
    }

    /// Every cell, or `None` if there are too many to list.
    fn listed(&self) -> Option<BTreeSet<Key>> {
        let total = self.cells.len() as i64 + self.areas.iter().map(size).sum::<i64>();
        (total <= ENUMERABLE).then(|| self.rects().flat_map(cells).collect())
    }

    /// The same cells as `other`.
    fn same(&self, other: &Deps) -> bool {
        match (self.listed(), other.listed()) {
            (Some(a), Some(b)) => a == b,
            _ => self == other,
        }
    }
}

/// What the static analysis knows of one formula.
#[derive(Clone, Debug)]
struct Analysis {
    expr: Rc<Expr>,
    /// Every cell and range named, in every argument.
    stat: Deps,
    /// What a constant condition leaves live.
    sel: Deps,
    clock: bool,
    seed: bool,
    /// `INFO("numfile")`.
    numfile: bool,
    /// Another function of the list of sheets (`SHEETS`, `SHEET(x)`, an
    /// `INDIRECT` whose text only a run can tell: a sheet it names may be
    /// the one appended).
    sheets: bool,
    /// The input cells the analysis looked at for a selector.
    selectors: Vec<Key>,
    /// Reads something only a run can tell (INDIRECT or OFFSET with a
    /// computed selector, `:` between expressions): what its last run
    /// resolved stands for it.
    dynamic: bool,
    /// `Some(true)` for a dynamic array whose shape its formula fixes,
    /// `None` for an array result the analysis cannot size.
    candidate: Option<bool>,
}

struct Walk<'a> {
    sheet: u32,
    names: &'a [String],
    scalar: &'a dyn Fn(Key) -> V,
    stat: Deps,
    sel: Deps,
    clock: bool,
    seed: bool,
    numfile: bool,
    sheets: bool,
    selectors: Vec<Key>,
    dynamic: bool,
}

impl Walk<'_> {
    fn add(&mut self, p: Option<Key>, active: bool) {
        if let Some(p) = p {
            self.stat.cells.push(p);
            if active {
                self.sel.cells.push(p);
            }
        }
    }

    fn add_area(&mut self, r: Rect, active: bool) {
        if r.1 == r.3 && r.2 == r.4 {
            return self.add(Some((r.0, r.1, r.2)), active);
        }
        self.stat.areas.push(r);
        if active {
            self.sel.areas.push(r);
        }
    }

    /// The value of a selector known without evaluating: a constant, or a
    /// cell holding no formula.
    fn value(&mut self, e: &Expr) -> V {
        match e {
            Expr::Number(n) => V::Num(*n),
            Expr::Text(s) => V::Str(s.clone()),
            Expr::Boolean(b) => V::Bool(*b),
            Expr::Cell {
                sheet: Some(s),
                row,
                column,
            } => {
                let p = (*s, *row, *column);
                self.selectors.push(p);
                (self.scalar)(p)
            }
            _ => V::Unknown,
        }
    }

    fn sheet_named(&self, name: &str) -> Option<u32> {
        let name = name.to_lowercase();
        self.names
            .iter()
            .position(|n| n.to_lowercase() == name)
            .map(|i| i as u32)
    }

    /// Walks `e`; returns the dimensions of a range, `(1, 1)` otherwise.
    fn walk(&mut self, e: &Expr, active: bool) -> (i32, i32) {
        match e {
            Expr::Cell { sheet, row, column } => {
                self.add(sheet.map(|s| (s, *row, *column)), active)
            }
            Expr::Range {
                sheet: Some(s),
                from,
                to,
            } => {
                self.add_area(span(*s, *from, *to), active);
                return ((from.0 - to.0).abs() + 1, (from.1 - to.1).abs() + 1);
            }
            Expr::Span(a, b) => {
                self.dynamic = true;
                self.walk(a, active);
                self.walk(b, active);
            }
            Expr::Binary(_, a, b) => {
                self.walk(a, active);
                self.walk(b, active);
            }
            Expr::Negate(a) => {
                self.walk(a, active);
            }
            Expr::Other(operands) => {
                for o in operands {
                    self.walk(o, active);
                }
            }
            Expr::Call(name, args) => self.call(name, args, active),
            _ => {}
        }
        (1, 1)
    }

    /// The cells read beside `criteria`: an area of `dims` from its corner.
    fn beside(&mut self, criteria: &Expr, dims: Option<(i32, i32)>, active: bool) {
        let corner = match criteria {
            Expr::Cell {
                sheet: Some(s),
                row,
                column,
            } => Some((*s, *row, *column)),
            Expr::Range {
                sheet: Some(s),
                from,
                to,
            } => Some((*s, from.0.min(to.0), from.1.min(to.1))),
            _ => None,
        };
        match (corner, dims) {
            (Some((s, r, c)), Some((h, w))) => {
                self.add_area((s, r, c, r + h - 1, c + w - 1), active);
            }
            _ => {
                self.dynamic = true;
                self.walk(criteria, active);
            }
        }
    }

    /// Walks the range whose shape a `*IF`/`*IFS` function iterates over.
    fn driver(&mut self, e: &Expr, active: bool) -> Option<(i32, i32)> {
        let dims = self.walk(e, active);
        matches!(
            e,
            Expr::Cell { sheet: Some(_), .. } | Expr::Range { sheet: Some(_), .. }
        )
        .then_some(dims)
    }

    fn call(&mut self, name: &str, args: &[Expr], active: bool) {
        match name {
            "NOW" | "TODAY" => self.clock = true,
            "RAND" | "RANDBETWEEN" | "RANDARRAY" => self.seed = true,
            "INFO" => self.numfile |= matches!(args, [Expr::Text(t)] if t == "numfile"),
            "SHEETS" => self.sheets = true,
            "SHEET" => self.sheets |= !args.is_empty(),
            _ => {}
        }
        match (name, args) {
            ("IF", [test, arms @ ..]) => {
                let flag = self.value(test);
                self.walk(test, active);
                for (i, arm) in arms.iter().enumerate() {
                    let live = flag.number().is_some() && flag.truthy() == (i == 0);
                    self.walk(arm, active && live);
                }
            }
            ("IFERROR", [first, rest @ ..]) => {
                self.walk(first, active);
                for e in rest {
                    self.walk(e, false);
                }
            }
            ("INDIRECT", [selector, rest @ ..]) => {
                self.walk(selector, active);
                match self.value(selector) {
                    V::Str(text) => match address(&text) {
                        Some((sheet, row, column)) => {
                            let sheet = match sheet {
                                Some(name) => self.sheet_named(&name),
                                None => Some(self.sheet),
                            };
                            self.add(sheet.map(|s| (s, row, column)), active);
                        }
                        None => self.dynamic = true,
                    },
                    V::Unknown => {
                        self.dynamic = true;
                        self.sheets = true;
                    }
                    _ => {}
                }
                for e in rest {
                    self.walk(e, active);
                }
            }
            (
                "OFFSET",
                [Expr::Cell {
                    sheet: Some(s),
                    row,
                    column,
                }, dy, dx],
            ) => {
                self.walk(dy, active);
                self.walk(dx, active);
                match (self.value(dy).number(), self.value(dx).number()) {
                    (Some(y), Some(x)) if y.abs() < 1e9 && x.abs() < 1e9 => {
                        let p = (*s, row + y.trunc() as i32, column + x.trunc() as i32);
                        self.add(Some(p), active);
                    }
                    _ => self.dynamic = true,
                }
            }
            ("OFFSET", [base, rest @ ..]) => {
                self.dynamic = true;
                if !matches!(base, Expr::Cell { .. } | Expr::Range { .. }) {
                    self.walk(base, active);
                }
                for e in rest {
                    self.walk(e, active);
                }
            }
            ("SUMIFS" | "AVERAGEIFS" | "MINIFS" | "MAXIFS", [sum, pairs @ ..])
                if !pairs.is_empty() && pairs.len() % 2 == 0 =>
            {
                let dims = self.driver(sum, active);
                for pair in pairs.chunks(2) {
                    self.beside(&pair[0], dims, active);
                    self.walk(&pair[1], active);
                }
            }
            ("COUNTIFS", [first, test, pairs @ ..]) if pairs.len() % 2 == 0 => {
                let dims = self.driver(first, active);
                self.walk(test, active);
                for pair in pairs.chunks(2) {
                    self.beside(&pair[0], dims, active);
                    self.walk(&pair[1], active);
                }
            }
            ("SUMIF" | "AVERAGEIF", [criteria_range, criteria, sum]) => {
                let dims = self.driver(sum, active);
                self.beside(criteria_range, dims, active);
                self.walk(criteria, active);
            }
            _ => {
                for a in args {
                    self.walk(a, active);
                }
            }
        }
    }
}

const ARRAY_FUNCTIONS: [&str; 12] = [
    "FILTER",
    "SORT",
    "SORTBY",
    "UNIQUE",
    "TRANSPOSE",
    "RANDARRAY",
    "HSTACK",
    "VSTACK",
    "TAKE",
    "DROP",
    "CHOOSECOLS",
    "CHOOSEROWS",
];

/// Whether `e` is a dynamic array whose shape the projection can tell:
/// `SEQUENCE`, a range, or an `IF` with such an arm. `None` for other array
/// results.
fn candidate(e: &Expr) -> Option<bool> {
    match e {
        Expr::Range { .. } | Expr::Span(..) => Some(true),
        Expr::Call(name, _) if name == "SEQUENCE" => Some(true),
        Expr::Call(name, args) if name == "IF" => {
            let arms: Vec<Option<bool>> = args.iter().skip(1).map(candidate).collect();
            if arms.contains(&None) {
                None
            } else {
                Some(arms.contains(&Some(true)))
            }
        }
        Expr::Call(name, _) if ARRAY_FUNCTIONS.contains(&name.as_str()) => None,
        Expr::Call(name, args) if name == "IFERROR" => args
            .iter()
            .all(|a| candidate(a) == Some(false))
            .then_some(false),
        Expr::Binary(_, a, b) => {
            (candidate(a) == Some(false) && candidate(b) == Some(false)).then_some(false)
        }
        Expr::Negate(a) => (candidate(a) == Some(false)).then_some(false),
        _ => Some(false),
    }
}

fn analyse(expr: Rc<Expr>, sheet: u32, names: &[String], scalar: &dyn Fn(Key) -> V) -> Analysis {
    let mut walk = Walk {
        sheet,
        names,
        scalar,
        stat: Deps::default(),
        sel: Deps::default(),
        clock: false,
        seed: false,
        numfile: false,
        sheets: false,
        selectors: Vec::new(),
        dynamic: false,
    };
    walk.walk(&expr, true);
    for deps in [&mut walk.stat, &mut walk.sel] {
        deps.cells.sort_unstable();
        deps.cells.dedup();
        deps.areas.sort_unstable();
        deps.areas.dedup();
    }
    walk.selectors.sort_unstable();
    walk.selectors.dedup();
    Analysis {
        candidate: candidate(&expr),
        expr,
        stat: walk.stat,
        sel: walk.sel,
        clock: walk.clock,
        seed: walk.seed,
        numfile: walk.numfile,
        sheets: walk.sheets,
        selectors: walk.selectors,
        dynamic: walk.dynamic,
    }
}

/// The formulas of one state of the workbook, indexed by what they read.
#[derive(Default)]
struct Index {
    analyses: HashMap<Key, Rc<Analysis>>,
    readers: HashMap<Key, Vec<Key>>,
    ranges: RectIndex,
    by_selector: HashMap<Key, Vec<Key>>,
}

impl Index {
    fn insert(&mut self, key: Key, analysis: Rc<Analysis>) {
        self.remove(key);
        for cell in &analysis.stat.cells {
            self.readers.entry(*cell).or_default().push(key);
        }
        for area in &analysis.stat.areas {
            self.ranges.insert(*area, key);
        }
        for cell in &analysis.selectors {
            self.by_selector.entry(*cell).or_default().push(key);
        }
        self.analyses.insert(key, analysis);
    }

    fn remove(&mut self, key: Key) {
        let Some(old) = self.analyses.remove(&key) else {
            return;
        };
        let forget = |map: &mut HashMap<Key, Vec<Key>>, cell: &Key| {
            if let Some(list) = map.get_mut(cell) {
                list.retain(|k| *k != key);
                if list.is_empty() {
                    map.remove(cell);
                }
            }
        };
        for cell in &old.stat.cells {
            forget(&mut self.readers, cell);
        }
        for area in &old.stat.areas {
            self.ranges.remove(*area, key);
        }
        for cell in &old.selectors {
            forget(&mut self.by_selector, cell);
        }
    }
}

/// The spill rectangle, anchor included, of every array with a projected
/// shape.
type Areas = BTreeMap<Key, Rect>;

/// One state of the static graph: the committed index, with the formulas in
/// `changed` replaced by those of `over`.
struct View<'a> {
    base: &'a Index,
    over: Option<&'a Index>,
    changed: Option<&'a HashSet<Key>>,
    areas: &'a Areas,
    raw: &'a dyn Fn(Key) -> bool,
    graph: &'a Graph,
}

impl View<'_> {
    fn analysis(&self, key: &Key) -> Option<&Rc<Analysis>> {
        if let Some(a) = self.over.and_then(|over| over.analyses.get(key)) {
            return Some(a);
        }
        if self.changed.is_some_and(|c| c.contains(key)) {
            return None;
        }
        self.base.analyses.get(key)
    }

    fn formulas(&self) -> Vec<Key> {
        let mut keys: Vec<Key> = self
            .base
            .analyses
            .keys()
            .filter(|k| !self.changed.is_some_and(|c| c.contains(k)))
            .copied()
            .collect();
        if let Some(over) = self.over {
            keys.extend(over.analyses.keys().copied());
        }
        keys.sort_unstable();
        keys
    }

    /// The formulas that read `cell`, by the static graph.
    fn readers(&self, cell: Key, out: &mut Vec<Key>) {
        let mut found = Vec::new();
        if let Some(list) = self.base.readers.get(&cell) {
            found.extend_from_slice(list);
        }
        self.base.ranges.query(cell, &mut found);
        if let Some(changed) = self.changed {
            found.retain(|k| !changed.contains(k));
        }
        if let Some(over) = self.over {
            if let Some(list) = over.readers.get(&cell) {
                found.extend_from_slice(list);
            }
            over.ranges.query(cell, &mut found);
        }
        let mut dynamic = Vec::new();
        self.graph.resolved_users(cell, &mut dynamic);
        found.extend(
            dynamic
                .into_iter()
                .filter(|k| self.analysis(k).is_some_and(|a| a.dynamic)),
        );
        found.sort_unstable();
        found.dedup();
        out.extend(found);
    }

    /// The cells of the array at `anchor` that hold no input, which depend
    /// on it.
    fn children(&self, anchor: &Key) -> Vec<Key> {
        match self.areas.get(anchor) {
            Some(r) => cells(*r)
                .filter(|p| p != anchor && !(self.raw)(*p))
                .collect(),
            None => Vec::new(),
        }
    }

    /// The cells on a cycle of the static graph, along the edges from a
    /// cell to what depends on it.
    fn cycles(&self) -> HashSet<Key> {
        let mut nodes: Vec<Key> = self.formulas();
        for anchor in self.areas.keys() {
            nodes.extend(self.children(anchor));
        }
        nodes.sort_unstable();
        nodes.dedup();
        let mut edges: HashMap<Key, Vec<Key>> = HashMap::with_capacity(nodes.len());
        for key in &nodes {
            let mut users = Vec::new();
            self.readers(*key, &mut users);
            users.extend(self.children(key));
            edges.insert(*key, users);
        }
        let mut cyclic = HashSet::new();
        for component in components(&nodes, &edges) {
            let looped = component.len() > 1 || edges[&component[0]].contains(&component[0]);
            if looped {
                cyclic.extend(component);
            }
        }
        cyclic
    }

    /// The selected precedents of `key`, cell by cell: none for a cell
    /// without a formula, `None` if too many to list.
    fn selected(&self, key: &Key) -> Option<BTreeSet<Key>> {
        match self.analysis(key) {
            Some(a) => a.sel.listed(),
            None => Some(BTreeSet::new()),
        }
    }

    /// The first cells on a cycle reached from `targets` along selected
    /// precedents, never crossing a cycle: where a reader enters it.
    fn entry_sites(&self, targets: &BTreeSet<Key>, cycles: &HashSet<Key>) -> BTreeSet<Key> {
        let mut found = BTreeSet::new();
        if cycles.is_empty() {
            return found;
        }
        let mut seen = HashSet::new();
        let mut todo: Vec<Key> = targets.iter().copied().collect();
        while let Some(p) = todo.pop() {
            if !seen.insert(p) {
                continue;
            }
            if cycles.contains(&p) {
                found.insert(p);
                continue;
            }
            let Some(a) = self.analysis(&p).cloned() else {
                continue;
            };
            for r in a.sel.rects() {
                if size(&r) <= ENUMERABLE {
                    todo.extend(cells(r));
                } else {
                    todo.extend(
                        self.formulas()
                            .into_iter()
                            .chain(cycles.iter().copied())
                            .filter(|q| inside(&r, *q)),
                    );
                }
            }
        }
        found
    }
}

/// What a spilling anchor reads, as rectangles.
type Reads = Vec<Rect>;

/// The spill layout at one point of a batch: each anchor's rectangle, what
/// it reads, and for an anchor with children its rectangle and obstruction
/// (0 an input in it, 1 it reads its own children, 2 neither).
struct Layout {
    areas: Areas,
    reads: HashMap<Key, Reads>,
    signatures: HashMap<Key, (Rect, u8)>,
}

fn is_sequence(e: &Expr) -> bool {
    matches!(e, Expr::Call(name, _) if name == "SEQUENCE")
}

/// The workbook as the spill projection sees it at one point of a batch.
struct Book<'a> {
    raws: HashMap<Key, Option<Rc<str>>>,
    exprs: HashMap<Key, Option<Rc<Expr>>>,
    base_raw: &'a BTreeMap<Key, String>,
    base_expr: &'a dyn Fn(Key) -> Option<Rc<Expr>>,
    values: &'a dyn Fn(Key) -> CellValue,
    owners: &'a HashMap<Key, Key>,
    anchors: BTreeMap<Key, Rc<Expr>>,
    sheets: u32,
    edited: HashSet<Key>,
}

impl Book<'_> {
    fn raw(&self, p: Key) -> Option<&str> {
        match self.raws.get(&p) {
            Some(raw) => raw.as_deref(),
            None => self.base_raw.get(&p).map(|s| s.as_str()),
        }
    }

    fn expr(&self, p: Key) -> Option<Rc<Expr>> {
        match self.exprs.get(&p) {
            Some(e) => e.clone(),
            None => (self.base_expr)(p),
        }
    }

    /// Whether an input is in `r`, the anchor's own cell aside.
    fn has_raw_in(&self, r: &Rect, anchor: Key) -> bool {
        if size(r) <= ENUMERABLE {
            return cells(*r).any(|p| p != anchor && self.raw(p).is_some());
        }
        self.base_raw
            .keys()
            .chain(self.raws.keys())
            .any(|p| *p != anchor && inside(r, *p) && self.raw(*p).is_some())
    }

    fn set(&mut self, p: Key, raw: &str, expr: Option<Rc<Expr>>) {
        self.edited.insert(p);
        self.raws
            .insert(p, (!raw.is_empty()).then(|| Rc::from(raw)));
        match expr.as_ref().filter(|e| candidate(e) == Some(true)) {
            Some(e) => {
                self.anchors.insert(p, e.clone());
            }
            None => {
                self.anchors.remove(&p);
            }
        }
        self.exprs.insert(p, expr);
    }

    fn sheet(&self, sheet: Option<u32>) -> Option<u32> {
        sheet.filter(|s| *s < self.sheets)
    }

    fn scalar(&self, e: &Expr, seen: &mut Vec<Key>) -> V {
        match e {
            Expr::Number(n) => V::Num(*n),
            Expr::Text(s) => V::Str(s.clone()),
            Expr::Boolean(b) => V::Bool(*b),
            Expr::Negate(a) => {
                let v = self.scalar(a, seen);
                match v.number() {
                    Some(n) => V::Num(-n),
                    None if matches!(v, V::Error | V::Unknown) => v,
                    None => V::Error,
                }
            }
            Expr::Call(name, args) if name == "IF" => {
                let Some(test) = args.first() else {
                    return V::Unknown;
                };
                let flag = self.scalar(test, seen);
                if matches!(flag, V::Unknown | V::Error) {
                    return flag;
                }
                match args.get(if flag.truthy() { 1 } else { 2 }) {
                    Some(arm) => self.scalar(arm, seen),
                    None => V::Bool(false),
                }
            }
            Expr::Call(name, args) if name == "IFERROR" && args.len() == 2 => {
                let v = self.scalar(&args[0], seen);
                if v == V::Error {
                    self.scalar(&args[1], seen)
                } else {
                    v
                }
            }
            Expr::Binary(op, a, b) if !matches!(*op, "&" | "^") => {
                let x = self.scalar(a, seen);
                let y = self.scalar(b, seen);
                if x == V::Unknown || y == V::Unknown {
                    return V::Unknown;
                }
                if x == V::Error || y == V::Error {
                    return V::Error;
                }
                binary(op, &x, &y)
            }
            Expr::Cell { sheet, row, column } => {
                let Some(s) = self.sheet(*sheet) else {
                    return V::Error;
                };
                let p = (s, *row, *column);
                if seen.contains(&p) {
                    return V::Error;
                }
                if !self.edited.is_empty() {
                    if let Some(expr) = self.expr(p) {
                        seen.push(p);
                        let v = self.scalar(&expr, seen);
                        seen.pop();
                        return v;
                    }
                }
                if self.edited.contains(&p) {
                    return decimal(self.raw(p).unwrap_or("0")).map_or(V::Error, V::Num);
                }
                match (self.values)(p) {
                    CellValue::Number(n) => V::Num(n),
                    CellValue::Boolean(b) => V::Bool(b),
                    CellValue::Blank => V::Num(0.0),
                    _ => V::Error,
                }
            }
            _ => V::Unknown,
        }
    }

    fn range(&self, sheet: Option<u32>, from: (i32, i32), to: (i32, i32)) -> Option<Rect> {
        self.sheet(sheet).map(|s| span(s, from, to))
    }

    /// The `(height, width)` an array formula asks for; `Err` when the
    /// projection cannot tell.
    fn dims(&self, e: &Expr) -> Result<Option<(i32, i32)>, ()> {
        match e {
            Expr::Call(name, args) if name == "IF" => {
                let flag = self.scalar(args.first().ok_or(())?, &mut Vec::new());
                if flag == V::Error {
                    return Ok(None);
                }
                if flag.number().is_none() {
                    return Err(());
                }
                match args.get(if flag.truthy() { 1 } else { 2 }) {
                    Some(arm) => self.dims(arm),
                    None => Ok(None),
                }
            }
            Expr::Range { sheet, from, to } => Ok(self
                .range(*sheet, *from, *to)
                .map(|r| (r.3 - r.1 + 1, r.4 - r.2 + 1))),
            Expr::Call(name, args) if name == "SEQUENCE" => {
                let numbers: Vec<V> = args
                    .iter()
                    .take(2)
                    .map(|a| self.scalar(a, &mut Vec::new()))
                    .collect();
                if numbers.contains(&V::Unknown) {
                    return Err(());
                }
                let Some(numbers) = numbers.iter().map(V::number).collect::<Option<Vec<f64>>>()
                else {
                    return Ok(None);
                };
                if !(1..=4).contains(&args.len()) || numbers.iter().any(|n| !n.is_finite()) {
                    return Ok(None);
                }
                let h = numbers[0].floor();
                let w = numbers.get(1).map_or(1.0, |n| n.floor());
                let fits = 0.0 < h
                    && h <= LAST_ROW as f64
                    && 0.0 < w
                    && w <= LAST_COLUMN as f64
                    && h * w <= 1e6;
                Ok(fits.then_some((h as i32, w as i32)))
            }
            Expr::Span(..) => Err(()),
            _ => Ok(None),
        }
    }

    /// The cells an array formula reads along its live arms.
    fn reads(&self, e: &Expr) -> Reads {
        match e {
            Expr::Range { sheet, from, to } => self.range(*sheet, *from, *to).into_iter().collect(),
            Expr::Cell { sheet, row, column } => self
                .sheet(*sheet)
                .map(|s| (s, *row, *column, *row, *column))
                .into_iter()
                .collect(),
            Expr::Call(name, args) if name == "IF" && !args.is_empty() => {
                let flag = self.scalar(&args[0], &mut Vec::new());
                let mut live = vec![&args[0]];
                if flag.number().is_some() {
                    live.extend(args.get(if flag.truthy() { 1 } else { 2 }));
                } else if flag != V::Error {
                    live.extend(&args[1..]);
                }
                live.into_iter().flat_map(|a| self.reads(a)).collect()
            }
            Expr::Call(name, args) if name == "IFERROR" && args.len() == 2 => {
                let first = self.scalar(&args[0], &mut Vec::new());
                if first == V::Error || (first == V::Unknown && !self.reads(&args[1]).is_empty()) {
                    args.iter().flat_map(|a| self.reads(a)).collect()
                } else {
                    self.reads(&args[0])
                }
            }
            Expr::Call(_, args) | Expr::Other(args) => {
                args.iter().flat_map(|a| self.reads(a)).collect()
            }
            Expr::Binary(_, a, b) | Expr::Span(a, b) => {
                let mut r = self.reads(a);
                r.extend(self.reads(b));
                r
            }
            Expr::Negate(a) => self.reads(a),
            _ => Vec::new(),
        }
    }

    fn layout(&self) -> Layout {
        let mut areas = Areas::new();
        for (anchor, expr) in &self.anchors {
            if let Ok(Some((h, w))) = self.dims(expr) {
                let (s, r, c) = *anchor;
                if r + h - 1 <= LAST_ROW && c + w - 1 <= LAST_COLUMN {
                    areas.insert(*anchor, (s, r, c, r + h - 1, c + w - 1));
                }
            }
        }
        let mut reads = HashMap::new();
        let mut signatures = HashMap::new();
        for (anchor, area) in &areas {
            let read = self.reads(&self.anchors[anchor]);
            if size(area) > 1 {
                let class = if self.has_raw_in(area, *anchor) {
                    0
                } else if reads_meet(&read, area, &[*anchor]) {
                    1
                } else {
                    2
                };
                signatures.insert(*anchor, (*area, class));
            }
            reads.insert(*anchor, read);
        }
        Layout {
            areas,
            reads,
            signatures,
        }
    }

    /// The anchors of a spill conflict pending in the committed state, which
    /// the next evaluation settles even without an edit: `(cycle roots,
    /// overlap roots)`.
    fn pending(&self, layout: &Layout) -> (BTreeSet<Key>, BTreeSet<Key>) {
        let areas = &layout.areas;
        let circ = CellValue::Error("#CIRC!".into());
        let circles: BTreeSet<Key> = areas
            .keys()
            .filter(|a| (self.values)(**a) == circ)
            .copied()
            .collect();
        let mut cycle_roots = BTreeSet::new();
        let mut overlap_roots = BTreeSet::new();
        let owned_by = |peer: Key, within: &dyn Fn(Key) -> bool| {
            self.owners
                .iter()
                .any(|(p, owner)| *owner == peer && within(*p))
        };
        let anchors: Vec<Key> = areas.keys().copied().collect();
        for (i, a) in anchors.iter().enumerate() {
            for b in &anchors[i + 1..] {
                if !circles.contains(a) && !circles.contains(b) {
                    continue;
                }
                for (circ, peer) in [(*a, *b), (*b, *a)] {
                    let (circ_area, peer_area) = (&areas[&circ], &areas[&peer]);
                    let (circ_reads, peer_reads) = (&layout.reads[&circ], &layout.reads[&peer]);
                    if !circles.contains(&circ)
                        || !is_sequence(&self.anchors[&circ])
                        || !reads_meet(circ_reads, circ_area, &[circ])
                    {
                        continue;
                    }
                    let read_by_circ = |p: Key| circ_reads.iter().any(|r| inside(r, p));
                    let unowned = !self.owners.keys().any(|p| {
                        (*p != circ && inside(circ_area, *p))
                            || (*p != peer && inside(peer_area, *p))
                    });
                    if is_sequence(&self.anchors[&peer])
                        && (owned_by(peer, &|p| {
                            p != peer && inside(peer_area, p) && read_by_circ(p)
                        }) || (circles.contains(&peer) && unowned))
                        && !reads_meet(peer_reads, peer_area, &[peer])
                        && !rects_meet(circ_area, peer_area, &[circ, peer])
                        && !self.has_raw_in(circ_area, circ)
                        && !self.has_raw_in(peer_area, peer)
                        && reads_meet(circ_reads, peer_area, &[peer])
                        && reads_meet(peer_reads, circ_area, &[circ])
                    {
                        cycle_roots.insert(circ);
                        cycle_roots.insert(peer);
                    }
                    if owned_by(peer, &|p| {
                        p != circ && inside(circ_area, p) && read_by_circ(p)
                    }) {
                        overlap_roots.insert(circ);
                        overlap_roots.insert(peer);
                    }
                }
            }
        }
        (cycle_roots, overlap_roots)
    }
}

/// Python's operators on the values of the shape expressions.
fn binary(op: &str, x: &V, y: &V) -> V {
    match (op, x.number(), y.number()) {
        ("+", Some(a), Some(b)) => V::Num(a + b),
        ("-", Some(a), Some(b)) => V::Num(a - b),
        ("*", Some(a), Some(b)) => V::Num(a * b),
        ("/", Some(_), Some(0.0)) => V::Error,
        ("/", Some(a), Some(b)) => V::Num(a / b),
        ("=", Some(a), Some(b)) => V::Bool(a == b),
        ("<>", Some(a), Some(b)) => V::Bool(a != b),
        ("<", Some(a), Some(b)) => V::Bool(a < b),
        (">", Some(a), Some(b)) => V::Bool(a > b),
        ("<=", Some(a), Some(b)) => V::Bool(a <= b),
        (">=", Some(a), Some(b)) => V::Bool(a >= b),
        _ => match (op, x, y) {
            ("+", V::Str(a), V::Str(b)) => V::Str(format!("{a}{b}")),
            ("*", V::Str(s), V::Bool(n)) | ("*", V::Bool(n), V::Str(s)) => {
                V::Str(if *n { s.clone() } else { String::new() })
            }
            ("=", V::Str(a), V::Str(b)) => V::Bool(a == b),
            ("<>", V::Str(a), V::Str(b)) => V::Bool(a != b),
            ("<", V::Str(a), V::Str(b)) => V::Bool(a < b),
            (">", V::Str(a), V::Str(b)) => V::Bool(a > b),
            ("<=", V::Str(a), V::Str(b)) => V::Bool(a <= b),
            (">=", V::Str(a), V::Str(b)) => V::Bool(a >= b),
            ("=", _, _) => V::Bool(false),
            ("<>", _, _) => V::Bool(true),
            _ => V::Error,
        },
    }
}

/// Whether the spill layout allows a full pass: an affected anchor changes
/// its signature between checkpoints (`spill_shape_change`), or competes
/// with another anchor for cells (`spill_overlap`).
fn spill_reason(
    before: &Layout,
    checkpoints: &[(Layout, Option<u32>)],
    affected: &HashSet<Key>,
    pending_overlap: &BTreeSet<Key>,
) -> Option<&'static str> {
    let mut touched: HashSet<Key> = affected.clone();
    touched.extend(pending_overlap);
    let mut overlap = !pending_overlap.is_empty();
    let mut shape = false;
    let mut previous = before;
    for (layout, new_sheet) in checkpoints {
        let anchors: BTreeSet<Key> = previous
            .areas
            .keys()
            .chain(layout.areas.keys())
            .copied()
            .collect();
        let mut reached: HashSet<Key> = touched.clone();
        for a in &anchors {
            let hit = |areas: &Areas| {
                areas
                    .get(a)
                    .is_some_and(|r| touched.iter().any(|p| p != a && inside(r, *p)))
            };
            if hit(&previous.areas) || hit(&layout.areas) {
                reached.insert(*a);
            }
        }
        if let Some(sheet) = new_sheet {
            for (a, reads) in &layout.reads {
                if reads.iter().any(|r| r.0 == *sheet) {
                    reached.insert(*a);
                }
            }
        }
        if anchors
            .iter()
            .any(|a| reached.contains(a) && previous.signatures.get(a) != layout.signatures.get(a))
        {
            shape = true;
        }
        for areas in [&previous.areas, &layout.areas] {
            let keys: Vec<&Key> = areas.keys().collect();
            for (i, a) in keys.iter().enumerate() {
                for b in &keys[i + 1..] {
                    if !(reached.contains(*a) || reached.contains(*b)) {
                        continue;
                    }
                    let (ra, rb) = (&areas[*a], &areas[*b]);
                    if inside(ra, **b) || inside(rb, **a) || rects_meet(ra, rb, &[**a, **b]) {
                        overlap = true;
                    }
                }
            }
        }
        previous = layout;
    }
    if overlap {
        Some("spill_overlap")
    } else if shape {
        Some("spill_shape_change")
    } else {
        None
    }
}

/// One operation of a batch.
pub(crate) enum Op<'a> {
    AddSheet(&'a str),
    Set(Key, &'a str),
}

/// What the policy reads of the committed workbook.
pub(crate) struct Committed<'a> {
    pub(crate) model: &'a Model<'static>,
    pub(crate) inputs: &'a BTreeMap<Key, String>,
    pub(crate) graph: &'a Graph,
    pub(crate) value: &'a dyn Fn(Key) -> CellValue,
    /// Whether the clock and the seed differ from the last evaluation's.
    pub(crate) clock_changed: bool,
    pub(crate) seed_changed: bool,
}

/// How one batch is to be evaluated.
pub(crate) struct Decision {
    /// The reason a full pass is allowed, if one is.
    pub(crate) reason: Option<&'static str>,
    /// The affected formulas of the final state.
    pub(crate) formulas: BTreeSet<Key>,
    over: Index,
    changed: HashSet<Key>,
    cycles: (Areas, HashSet<Key>),
    names: Vec<String>,
}

/// The static graph of the committed state, kept across batches.
#[derive(Default)]
pub(crate) struct Policy {
    index: Index,
    names: Vec<String>,
    /// Whether `index` describes the committed inputs: writes outside a
    /// batch do not keep it.
    synced: bool,
    /// The cycles of the committed static graph, with the layout they were
    /// found with.
    cycles: Option<(Areas, HashSet<Key>)>,
}

fn sheet_names(model: &Model) -> Vec<String> {
    model
        .workbook
        .worksheets
        .iter()
        .map(|w| w.name.clone())
        .collect()
}

fn parse(model: &Model, names: &[String], key: Key, input: &str) -> Option<Rc<Expr>> {
    let formula = model.chisel_formula_text(input)?;
    Some(Rc::new(
        model.chisel_parse(formula, names, key.0, key.1, key.2),
    ))
}

impl Policy {
    /// Forgets the committed graph: something other than a batch wrote.
    pub(crate) fn invalidate(&mut self) {
        self.synced = false;
    }

    fn sync(&mut self, c: &Committed) {
        if self.synced {
            return;
        }
        let names = sheet_names(c.model);
        let exprs: Vec<(Key, Rc<Expr>)> = c
            .inputs
            .iter()
            .filter_map(|(key, input)| parse(c.model, &names, *key, input).map(|e| (*key, e)))
            .collect();
        let formulas: HashSet<Key> = exprs.iter().map(|(k, _)| *k).collect();
        let scalar = |p: Key| -> V {
            if formulas.contains(&p) {
                return V::Unknown;
            }
            literal(c.inputs.get(&p).map_or("", |s| s.as_str()))
        };
        let mut index = Index::default();
        for (key, e) in exprs {
            index.insert(key, Rc::new(analyse(e, key.0, &names, &scalar)));
        }
        self.index = index;
        self.names = names;
        self.cycles = None;
        self.synced = true;
    }

    /// Decides how the batch `ops` is to be evaluated, before any of it is
    /// applied.
    pub(crate) fn decide(&mut self, c: &Committed, ops: &[Op]) -> Decision {
        self.sync(c);
        let mut names = self.names.clone();
        for op in ops {
            if let Op::AddSheet(name) = op {
                names.push(name.to_string());
            }
        }
        let appended = names.len() != self.names.len();

        // The inputs after the batch, and every formula written, parsed.
        let mut projected: HashMap<Key, Option<Rc<str>>> = HashMap::new();
        let mut parsed: Vec<Option<Rc<Expr>>> = Vec::with_capacity(ops.len());
        let mut written: HashMap<Key, Option<Rc<Expr>>> = HashMap::new();
        let mut edits: BTreeSet<Key> = BTreeSet::new();
        for op in ops {
            let expr = match op {
                Op::Set(key, input) => {
                    let expr = parse(c.model, &names, *key, input);
                    edits.insert(*key);
                    projected.insert(*key, (!input.is_empty()).then(|| Rc::from(*input)));
                    written.insert(*key, expr.clone());
                    expr
                }
                Op::AddSheet(_) => None,
            };
            parsed.push(expr);
        }
        let raw_now = |p: Key| -> Option<&str> {
            match projected.get(&p) {
                Some(raw) => raw.as_deref(),
                None => c.inputs.get(&p).map(|s| s.as_str()),
            }
        };

        // Analyses redone: written formulas, those whose selector was
        // written and, when a sheet is added, all of them.
        let mut redo: BTreeSet<Key> = edits.clone();
        if appended {
            redo.extend(self.index.analyses.keys().copied());
        } else {
            for key in &edits {
                if let Some(users) = self.index.by_selector.get(key) {
                    redo.extend(users.iter().copied());
                }
            }
        }
        let is_formula = |p: Key| -> bool {
            match written.get(&p) {
                Some(e) => e.is_some(),
                None => self.index.analyses.contains_key(&p),
            }
        };
        let new_scalar = |p: Key| -> V {
            if is_formula(p) {
                return V::Unknown;
            }
            literal(raw_now(p).unwrap_or(""))
        };
        let mut over = Index::default();
        let mut changed: HashSet<Key> = HashSet::new();
        for key in &redo {
            let expr = match written.get(key) {
                Some(e) => e.clone(),
                None => self.index.analyses.get(key).map(|a| {
                    let input = c.inputs.get(key).map_or("", |s| s.as_str());
                    match appended {
                        true => {
                            parse(c.model, &names, *key, input).unwrap_or_else(|| a.expr.clone())
                        }
                        false => a.expr.clone(),
                    }
                }),
            };
            changed.insert(*key);
            if let Some(expr) = expr {
                over.insert(*key, Rc::new(analyse(expr, key.0, &names, &new_scalar)));
            }
        }

        // Spill owners of the committed state.
        let mut owners: HashMap<Key, Key> = HashMap::new();
        let mut owned: HashMap<Key, Vec<Key>> = HashMap::new();
        if c.graph.footprints().next().is_some() || !c.graph.anchors.is_empty() {
            for ((sheet, row, column), (ar, ac)) in c.model.chisel_spill_cells() {
                owners.insert((sheet, row, column), (sheet, ar, ac));
                owned
                    .entry((sheet, ar, ac))
                    .or_default()
                    .push((sheet, row, column));
            }
        }

        // The spill layout before the batch, at every sheet it adds, and
        // after it.
        let old_expr = |p: Key| self.index.analyses.get(&p).map(|a| a.expr.clone());
        let new_expr = |p: Key| match over.analyses.get(&p) {
            Some(a) => Some(a.expr.clone()),
            None if changed.contains(&p) => None,
            None => self.index.analyses.get(&p).map(|a| a.expr.clone()),
        };
        let anchors_of = |exprs: &dyn Fn(Key) -> Option<Rc<Expr>>| -> BTreeMap<Key, Rc<Expr>> {
            self.index
                .analyses
                .iter()
                .filter(|(_, a)| a.candidate == Some(true))
                .filter_map(|(k, _)| exprs(*k).map(|e| (*k, e)))
                .collect()
        };
        let prior = Book {
            raws: HashMap::new(),
            exprs: HashMap::new(),
            base_raw: c.inputs,
            base_expr: &old_expr,
            values: c.value,
            owners: &owners,
            anchors: anchors_of(&old_expr),
            sheets: self.names.len() as u32,
            edited: HashSet::new(),
        };
        let before = prior.layout();
        let (pending_cycle, pending_overlap) = prior.pending(&before);
        let mut book = Book {
            raws: HashMap::new(),
            exprs: HashMap::new(),
            base_raw: c.inputs,
            base_expr: &new_expr,
            values: c.value,
            owners: &owners,
            anchors: anchors_of(&new_expr),
            sheets: self.names.len() as u32,
            edited: HashSet::new(),
        };
        let mut checkpoints: Vec<(Layout, Option<u32>)> = Vec::new();
        for (op, expr) in ops.iter().zip(&parsed) {
            match op {
                Op::Set(key, input) => book.set(*key, input, expr.clone()),
                Op::AddSheet(_) => {
                    book.sheets += 1;
                    checkpoints.push((book.layout(), Some(book.sheets - 1)));
                }
            }
        }
        checkpoints.push((book.layout(), None));
        let after = &checkpoints.last().expect("final layout").0.areas;

        let old_raw = |p: Key| c.inputs.contains_key(&p);
        let new_raw = |p: Key| raw_now(p).is_some();
        let old = View {
            base: &self.index,
            over: None,
            changed: None,
            areas: &before.areas,
            raw: &old_raw,
            graph: c.graph,
        };
        let new = View {
            base: &self.index,
            over: Some(&over),
            changed: Some(&changed),
            areas: after,
            raw: &new_raw,
            graph: c.graph,
        };

        // The seeds, and everything that reads them.
        let mut seeds: BTreeSet<Key> = edits.clone();
        seeds.extend(&pending_cycle);
        seeds.extend(&pending_overlap);
        let formulas = new.formulas();
        for key in &formulas {
            let a = new.analysis(key).expect("a formula of the view");
            if (a.clock && c.clock_changed)
                || (a.seed && c.seed_changed)
                || (appended && (a.numfile || a.sheets))
            {
                seeds.insert(*key);
            }
            if appended {
                if let Some(was) = old.analysis(key) {
                    if !was.stat.same(&a.stat) {
                        seeds.insert(*key);
                    }
                }
            }
        }
        for areas in [&before.areas, after] {
            for (anchor, r) in areas {
                if edits.iter().any(|p| p != anchor && inside(r, *p)) {
                    seeds.insert(*anchor);
                }
            }
        }
        // An array the projection cannot size (`A1#`, FILTER, ...) whose
        // committed area, spilled over or wanted, is written.
        for p in &edits {
            for anchor in c.graph.covering(*p) {
                if anchor != *p
                    && !before.areas.contains_key(&anchor)
                    && !after.contains_key(&anchor)
                {
                    seeds.insert(anchor);
                }
            }
        }
        let mut affected: HashSet<Key> = HashSet::new();
        let mut todo: Vec<Key> = seeds.iter().copied().collect();
        affected.extend(&todo);
        let mut users = Vec::new();
        while let Some(p) = todo.pop() {
            users.clear();
            new.readers(p, &mut users);
            if let Some(r) = after.get(&p) {
                if size(r) > 1 && !book.has_raw_in(r, p) {
                    users.extend(cells(*r).filter(|q| *q != p));
                }
            }
            if let Some(children) = owned.get(&p) {
                users.extend(children.iter().copied());
            }
            for u in users.drain(..) {
                if affected.insert(u) {
                    todo.push(u);
                }
            }
        }

        // Cycles of the old and of the new static graph.
        let dynamic = self.index.analyses.values().any(|a| a.dynamic)
            || over.analyses.values().any(|a| a.dynamic);
        let old_cycles = match &self.cycles {
            Some((areas, cycles)) if !dynamic && *areas == before.areas => cycles.clone(),
            _ => old.cycles(),
        };
        let structural = dynamic
            || !changed.is_empty()
            || *after != before.areas
            || edits.iter().any(|p| {
                before
                    .areas
                    .values()
                    .chain(after.values())
                    .any(|r| inside(r, *p))
            });
        let new_cycles = if structural {
            new.cycles()
        } else {
            old_cycles.clone()
        };

        let circ = CellValue::Error("#CIRC!".into());
        let mut cycle = affected
            .iter()
            .any(|p| old_cycles.contains(p) || new_cycles.contains(p) || (c.value)(*p) == circ);
        if !cycle && !(old_cycles.is_empty() && new_cycles.is_empty()) {
            // A reader whose selected precedents change may enter a cycle
            // elsewhere than before.
            for p in &affected {
                let (Some(was), Some(now)) = (old.selected(p), new.selected(p)) else {
                    continue;
                };
                if was == now {
                    continue;
                }
                let removed: BTreeSet<Key> = was.difference(&now).copied().collect();
                let added: BTreeSet<Key> = now.difference(&was).copied().collect();
                if old.entry_sites(&removed, &old_cycles) != new.entry_sites(&added, &new_cycles) {
                    cycle = true;
                    break;
                }
            }
        }

        let reason = if cycle {
            Some("cycle")
        } else {
            spill_reason(&before, &checkpoints, &affected, &pending_overlap)
        };
        let affected_formulas = affected
            .iter()
            .filter(|p| new.analysis(p).is_some())
            .copied()
            .collect();
        let after = after.clone();
        Decision {
            reason,
            formulas: affected_formulas,
            over,
            changed,
            cycles: (after, new_cycles),
            names,
        }
    }

    /// Makes the state `decision` was taken for the committed one.
    pub(crate) fn commit(&mut self, decision: Decision) {
        for key in &decision.changed {
            self.index.remove(*key);
        }
        for (key, analysis) in decision.over.analyses {
            self.index.insert(key, analysis);
        }
        self.cycles = Some(decision.cycles);
        self.names = decision.names;
    }

    /// `formulas` ordered so that each comes after the others it reads, by
    /// the committed static graph.
    pub(crate) fn order(&self, formulas: &BTreeSet<Key>, graph: &Graph) -> Vec<Key> {
        let areas = Areas::new();
        let raw = |_: Key| true;
        let view = View {
            base: &self.index,
            over: None,
            changed: None,
            areas: &areas,
            raw: &raw,
            graph,
        };
        let readers = |key: Key| {
            let mut users = Vec::new();
            view.readers(key, &mut users);
            users.retain(|u| formulas.contains(u));
            users
        };
        let mut done: HashSet<Key> = HashSet::new();
        let mut post: Vec<Key> = Vec::new();
        for root in formulas {
            if !done.insert(*root) {
                continue;
            }
            let mut stack: Vec<(Key, Vec<Key>)> = vec![(*root, readers(*root))];
            while let Some((at, next)) = stack.last_mut() {
                match next.pop() {
                    Some(u) => {
                        if done.insert(u) {
                            let r = readers(u);
                            stack.push((u, r));
                        }
                    }
                    None => {
                        post.push(*at);
                        stack.pop();
                    }
                }
            }
        }
        post.reverse();
        post
    }
}
