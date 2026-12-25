//! Formula lineage, resolved outside IronCalc's evaluator.
//!
//! After a committed batch, the first query walks the stored parse of each
//! formula (IronCalc's own parser output, kept in `Model::parsed_formulas`).
//! References are coordinates until a value consumes them. Which arguments
//! a selector (`IF`, `CHOOSE`, `IFERROR`, `IFNA`, `SWITCH`, `IFS`)
//! evaluates and where `INDIRECT` and `OFFSET` point is not re-derived
//! here: IronCalc evaluates probe formulas over the committed values on a
//! frozen scratch copy (see `probe.rs`) and the walk reads its answers.
//! When an answer cannot be trusted (a volatile or position-dependent
//! function, a lambda, a predicate that reads its own cycle or a `#CIRC!`
//! value) the arguments it would decide become *possible* reads, which
//! never confirm a cycle. The result is a direct-read graph over stable
//! addresses, from which `trace_cell` takes a closure and
//! `verify_integrity` audits a separate static graph of what formulas
//! mention, see [`static_mentions`].

use std::collections::{BTreeMap, HashMap};
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::Arc;

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::parser::{new_parser_english, Node, Parser};
use engine_base::expressions::token::{Error, OpCompare, TokenType};
use engine_base::expressions::types::CellReferenceRC;
use engine_base::types::Cell;
use engine_base::Model;

use crate::probe::{Pv, Scratch};
use crate::{Addr, CellValue, Key, LineageNode, LineageProof, Reads, LAST_COLUMN, LAST_ROW};

/// FxHash: the graph is keyed by small integer triples.
#[derive(Default, Clone, Copy)]
pub(crate) struct Fx(u64);

impl Hasher for Fx {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for b in bytes {
            self.write_u64(*b as u64);
        }
    }
    fn write_u32(&mut self, n: u32) {
        self.write_u64(n as u64);
    }
    fn write_i32(&mut self, n: i32) {
        self.write_u64(n as u32 as u64);
    }
    fn write_u64(&mut self, n: u64) {
        self.0 = (self.0.rotate_left(5) ^ n).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
    fn write_usize(&mut self, n: usize) {
        self.write_u64(n as u64);
    }
}

pub(crate) type FxMap<K, V> = HashMap<K, V, BuildHasherDefault<Fx>>;

/// An inclusive rectangle on one sheet (by tab index).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub(crate) struct Rect {
    pub sheet: u32,
    pub r1: i32,
    pub c1: i32,
    pub r2: i32,
    pub c2: i32,
}

impl Rect {
    fn new(sheet: u32, ra: i32, ca: i32, rb: i32, cb: i32) -> Option<Rect> {
        let (r1, r2) = (ra.min(rb), ra.max(rb));
        let (c1, c2) = (ca.min(cb), ca.max(cb));
        (r1 >= 1 && r2 <= LAST_ROW && c1 >= 1 && c2 <= LAST_COLUMN).then_some(Rect {
            sheet,
            r1,
            c1,
            r2,
            c2,
        })
    }

    fn single(&self) -> bool {
        self.r1 == self.r2 && self.c1 == self.c2
    }

    /// Every address, row by row.
    fn members(self) -> impl Iterator<Item = Key> {
        (self.r1..=self.r2).flat_map(move |r| (self.c1..=self.c2).map(move |c| (self.sheet, r, c)))
    }

    /// An absolute, sheet-qualified range node over this rectangle.
    fn node(&self, sheet_name: String) -> Node {
        Node::RangeKind {
            sheet_name: Some(sheet_name),
            sheet_index: self.sheet,
            absolute_row1: true,
            absolute_column1: true,
            row1: self.r1,
            column1: self.c1,
            absolute_row2: true,
            absolute_column2: true,
            row2: self.r2,
            column2: self.c2,
        }
    }
}

#[derive(Clone, Copy)]
struct Ctx {
    sheet: u32,
    row: i32,
    col: i32,
}

impl Ctx {
    fn key(&self) -> Key {
        (self.sheet, self.row, self.col)
    }
}

/// A node evaluated in the context of one formula cell.
type Site = (Key, usize);

fn site(ctx: Ctx, node: &Node) -> Site {
    (ctx.key(), node as *const Node as usize)
}

/// What a dynamic reference resolved to.
#[derive(Clone, Debug)]
enum Target {
    Area(Rect),
    Error(Error),
    /// Every rectangle one of the finitely many values its arguments can
    /// take resolves to (an error resolves to none), and whether INDIRECT
    /// reads its mode argument: always, never, or `None` for sometimes.
    Candidates {
        rects: Vec<Rect>,
        mode: Option<bool>,
    },
    /// No enumerable set of destinations.
    Unknown,
}

enum Ref {
    /// Not a reference-valued expression.
    No,
    /// A reference, resolved to a rectangle or to nothing (an error).
    /// `possible` when the selector that chose it cannot be trusted.
    Area { rect: Option<Rect>, possible: bool },
    /// One of these rectangles, or none: every one is only possible.
    Candidates(Vec<Rect>),
    /// A reference whose target is not known and cannot be bounded.
    Unknown,
}

#[derive(Clone)]
enum NameDef {
    Area(Option<Rect>),
    Expr(Arc<Node>),
}

#[derive(Clone, Copy, PartialEq)]
enum Fun {
    If,
    Choose,
    IfError,
    IfNa,
    Switch,
    Ifs,
    Sum,
    Indirect,
    Offset,
    /// Skips nested SUBTOTAL calls and cells whose formula is one.
    Subtotal,
    /// Inspects the syntax of its argument, see [`gives_reference`].
    IsRef,
    Index,
    Let,
    /// Takes references for their coordinates only.
    Coordinates,
    /// Volatile, or depends on the formula's sheet or on formula identity:
    /// a probe on a frozen scratch sheet cannot reproduce it.
    Unfaithful,
    /// Tests ranges against criteria, see [`Walk`].
    Criteria(Walk),
    Other,
}

/// How a criteria function reads its ranges (upstream `if_ifs.rs`). It walks
/// the cells of one range argument and reads every other range argument at
/// the same offsets from that range's own top left corner, whatever size
/// that range was authored with: `SUMIFS(A1:A2,D1,"x")` reads D1 and D2.
#[derive(Clone, Copy, PartialEq)]
enum Walk {
    /// `SUMIFS`, `AVERAGEIFS`, `MINIFS`, `MAXIFS`: the first argument is
    /// walked; the range of each `range, criterion` pair after it follows.
    First,
    /// `COUNTIFS`: the first range is walked; the range of each later pair
    /// follows.
    Pairs,
    /// `SUMIF`, `AVERAGEIF`: a third argument is walked and the first
    /// follows; with two arguments the one range is walked as authored.
    Third,
}

impl Walk {
    /// The walked argument and the arguments read in its shape, for a call
    /// with `len` arguments that IronCalc accepts.
    fn reshaped(self, len: usize) -> Option<(usize, Vec<usize>)> {
        match self {
            Walk::First if len >= 3 && len % 2 == 1 => Some((0, (1..len).step_by(2).collect())),
            Walk::Pairs if len >= 2 && len.is_multiple_of(2) => {
                Some((0, (2..len).step_by(2).collect()))
            }
            Walk::Third if len == 3 => Some((2, vec![0])),
            _ => None,
        }
    }
}

/// The cells a criteria function reads from the range `onto` while it walks
/// a range shaped like `walked`: the same shape from `onto`'s top left
/// corner, as far as the sheet goes.
fn reshape(walked: Rect, onto: Rect) -> Option<Rect> {
    Rect::new(
        onto.sheet,
        onto.r1,
        onto.c1,
        (onto.r1 + (walked.r2 - walked.r1)).min(LAST_ROW),
        (onto.c1 + (walked.c2 - walked.c1)).min(LAST_COLUMN),
    )
}

/// The functions probes are built from.
#[derive(Clone, Copy)]
enum Make {
    Type,
    If,
    Choose,
    IfNa,
    Switch,
    Ifs,
    Row,
    Column,
    Rows,
    Columns,
    Min,
    Abs,
    Hyperlink,
    Cell,
}

/// Functions are identified by comparing with exemplars parsed by
/// IronCalc's parser, since its function enum is not exported.
struct Functions {
    known: Vec<(Node, Fun)>,
    makers: Option<Vec<Node>>,
}

impl Functions {
    fn new(parser: &mut Parser) -> Self {
        let context = CellReferenceRC {
            sheet: "Sheet1".into(),
            row: 1,
            column: 1,
        };
        let mut parse = |text: &str| {
            Some(parser.parse(text, &context)).filter(|n| matches!(n, Node::FunctionKind { .. }))
        };
        let exemplars = [
            ("IF(1,1)", Fun::If),
            ("CHOOSE(1,1)", Fun::Choose),
            ("IFERROR(1,1)", Fun::IfError),
            ("IFNA(1,1)", Fun::IfNa),
            ("SWITCH(1,1,1)", Fun::Switch),
            ("IFS(1,1)", Fun::Ifs),
            ("SUM(1)", Fun::Sum),
            ("INDIRECT(1)", Fun::Indirect),
            ("OFFSET(A1,1,1)", Fun::Offset),
            ("SUBTOTAL(9,A1)", Fun::Subtotal),
            ("LET(x,1,x)", Fun::Let),
            ("ISREF(A1)", Fun::IsRef),
            ("INDEX(A1,1)", Fun::Index),
            ("SUMIFS(A1,A1,1)", Fun::Criteria(Walk::First)),
            ("AVERAGEIFS(A1,A1,1)", Fun::Criteria(Walk::First)),
            ("MINIFS(A1,A1,1)", Fun::Criteria(Walk::First)),
            ("MAXIFS(A1,A1,1)", Fun::Criteria(Walk::First)),
            ("COUNTIFS(A1,1)", Fun::Criteria(Walk::Pairs)),
            ("SUMIF(A1,1)", Fun::Criteria(Walk::Third)),
            ("AVERAGEIF(A1,1)", Fun::Criteria(Walk::Third)),
            ("ROW(A1)", Fun::Coordinates),
            ("COLUMN(A1)", Fun::Coordinates),
            ("ROWS(A1)", Fun::Coordinates),
            ("COLUMNS(A1)", Fun::Coordinates),
            ("RAND()", Fun::Unfaithful),
            ("RANDBETWEEN(1,2)", Fun::Unfaithful),
            ("RANDARRAY(1)", Fun::Unfaithful),
            ("NOW()", Fun::Unfaithful),
            ("TODAY()", Fun::Unfaithful),
            ("SHEET()", Fun::Unfaithful),
            ("SHEETS()", Fun::Unfaithful),
            ("CELL(\"type\")", Fun::Unfaithful),
            ("INFO(\"system\")", Fun::Unfaithful),
            ("ISFORMULA(A1)", Fun::Unfaithful),
            ("FORMULATEXT(A1)", Fun::Unfaithful),
            ("HYPERLINK(\"a\")", Fun::Unfaithful),
        ];
        let known = exemplars
            .iter()
            .filter_map(|(text, fun)| parse(text).map(|node| (node, *fun)))
            .collect();
        let makers = [
            "TYPE(1)",
            "IF(1,1,1)",
            "CHOOSE(1,1)",
            "IFNA(1,1)",
            "SWITCH(1,1,1)",
            "IFS(1,1)",
            "ROW(A1)",
            "COLUMN(A1)",
            "ROWS(A1)",
            "COLUMNS(A1)",
            "MIN(1)",
            "ABS(1)",
            "HYPERLINK(\"a\")",
            "CELL(\"filename\",A1)",
        ]
        .iter()
        .map(|text| parse(text))
        .collect();
        Functions { known, makers }
    }

    fn of(&self, node: &Node) -> Fun {
        self.known
            .iter()
            .find(|(exemplar, _)| same_function(node, exemplar))
            .map_or(Fun::Other, |(_, fun)| *fun)
    }

    /// A call of `which` with `args`.
    fn call(&self, which: Make, args: Vec<Node>) -> Option<Node> {
        let mut node = self.makers.as_ref()?[which as usize].clone();
        if let Node::FunctionKind { args: slot, .. } = &mut node {
            *slot = args;
        }
        Some(node)
    }
}

pub(crate) fn same_function(a: &Node, b: &Node) -> bool {
    matches!((a, b), (Node::FunctionKind { kind: x, .. }, Node::FunctionKind { kind: y, .. }) if x == y)
}

/// IronCalc's English parser over the workbook's sheets and defined names.
pub(crate) fn parser(model: &Model<'static>) -> Parser<'static> {
    let worksheets: Vec<String> = model
        .workbook
        .worksheets
        .iter()
        .map(|w| w.get_name())
        .collect();
    let defined = model
        .workbook
        .defined_names
        .iter()
        .map(|d| {
            let scope = d.sheet_id.and_then(|id| {
                model
                    .workbook
                    .worksheets
                    .iter()
                    .position(|w| w.sheet_id == id)
                    .map(|i| i as u32)
            });
            (d.name.clone(), scope, d.formula.clone())
        })
        .collect();
    new_parser_english(worksheets, defined, HashMap::new())
}

fn num(n: f64) -> Node {
    Node::NumberKind(n)
}

fn equals(left: Node, right: Node) -> Node {
    Node::CompareKind {
        kind: OpCompare::Equal,
        left: Box::new(left),
        right: Box::new(right),
    }
}

/// Reads collected by a walk: confirmed reads, possible reads, whether
/// some read is only partly known, and whether some read has no enumerable
/// set of destinations at all (it may read any cell).
#[derive(Default)]
pub(crate) struct Sink {
    pub reads: Vec<Key>,
    pub possible: Vec<Key>,
    pub approximate: bool,
    pub wild: bool,
}

impl Sink {
    fn take(&mut self, rect: Rect, possible: bool) {
        if possible {
            self.possible.extend(rect.members());
        } else {
            self.reads.extend(rect.members());
        }
    }

    fn merge(&mut self, other: Sink, possible: bool) {
        if possible {
            self.possible.extend(other.reads);
        } else {
            self.reads.extend(other.reads);
        }
        self.possible.extend(other.possible);
        self.approximate |= other.approximate;
        self.wild |= other.wild;
    }

    fn unknown(&mut self) {
        self.approximate = true;
        self.wild = true;
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Mode {
    /// Takes every argument and asks for the probes it lacks.
    Plan,
    /// Takes every argument: a superset of the reads, for static cycles.
    Superset,
    /// Takes what IronCalc's answers select.
    Exact,
}

/// Why a probe could not be built.
enum Bad {
    /// It needs a nested `INDIRECT` that is not resolved yet.
    Defer,
    /// It cannot be evaluated faithfully on the scratch copy.
    Unfaithful,
}

/// The probes of one site. `sets` has one set of probes per variant of the
/// arguments; a site whose arguments IronCalc can evaluate faithfully has
/// exactly one, and `variants` is false.
struct Ask {
    site: Site,
    ctx: Ctx,
    fun: Fun,
    sets: Vec<Vec<Node>>,
    variants: bool,
}

/// Most argument variants enumerated for one dynamic reference.
const MAX_VARIANTS: usize = 64;

#[derive(Default)]
struct Plan {
    pending: Vec<Ask>,
    /// Calls of each function and argument count, with zeros for arguments.
    arity: Vec<((String, usize), Node)>,
    deferred: usize,
}

/// Resolves the direct reads of formulas against committed values.
pub(crate) struct Resolver<'m> {
    model: &'m Model<'static>,
    values: &'m Values,
    parser: Parser<'static>,
    functions: Functions,
    names: HashMap<(String, Option<u32>), NameDef>,
    mode: Mode,
    plan: Plan,
    /// IronCalc's answer to each site's probes; `None` when it has none.
    answers: FxMap<Site, Option<Vec<Pv>>>,
    /// Where each `INDIRECT` site points.
    targets: FxMap<Site, Target>,
    /// Static cycle of each cell that has one.
    cycles: FxMap<Key, u32>,
    /// Whether IronCalc rejects a function called with so many arguments,
    /// by function and argument count; `None` when it could not tell.
    arity: HashMap<(String, usize), Option<bool>>,
    /// Cells whose stored formula is a SUBTOTAL call, which upstream
    /// SUBTOTAL skips by formula identity. The frozen copy erases it.
    subtotals: FxMap<Key, ()>,
}

/// The positions of a selector's arguments that decide what it reads next.
fn control(fun: Fun, i: usize, len: usize) -> bool {
    match fun {
        Fun::Switch => i == 0 || (i % 2 == 1 && i < 1 + 2 * ((len - 1) / 2)),
        Fun::Ifs => i.is_multiple_of(2),
        _ => i == 0,
    }
}

impl<'m> Resolver<'m> {
    pub(crate) fn new(model: &'m Model<'static>, values: &'m Values) -> Self {
        let mut parser = parser(model);
        let functions = Functions::new(&mut parser);
        Resolver {
            model,
            values,
            parser,
            functions,
            names: HashMap::new(),
            mode: Mode::Exact,
            plan: Plan::default(),
            answers: FxMap::default(),
            targets: FxMap::default(),
            cycles: FxMap::default(),
            arity: HashMap::new(),
            subtotals: FxMap::default(),
        }
    }

    fn sheet_index(&self, name: &str) -> Option<u32> {
        let upper = name.to_uppercase();
        self.model
            .workbook
            .worksheets
            .iter()
            .position(|w| w.get_name().to_uppercase() == upper)
            .map(|i| i as u32)
    }

    /// A1 text naming one cell or one range as a single reference token.
    fn reference_text(&self, text: &str, sheet: Option<u32>) -> Option<Option<Rect>> {
        let locale = engine_base::locale::get_locale("en").ok()?;
        let language = engine_base::language::get_language("en").ok()?;
        let mut lexer = Lexer::new(text, LexerMode::A1, locale, language);
        let token = lexer.next_token();
        if lexer.next_token() != TokenType::EOF {
            return None;
        }
        let sheet_of = |name: Option<String>| match name {
            Some(name) => self.sheet_index(&name),
            None => sheet,
        };
        match token {
            TokenType::Reference {
                sheet: name,
                row,
                column,
                ..
            } => Some(sheet_of(name).and_then(|s| Rect::new(s, row, column, row, column))),
            TokenType::Range {
                sheet: name,
                left,
                right,
            } => Some(
                sheet_of(name)
                    .and_then(|s| Rect::new(s, left.row, left.column, right.row, right.column)),
            ),
            _ => None,
        }
    }

    fn name(&mut self, formula: &str, scope: Option<u32>) -> Option<NameDef> {
        let key = (formula.to_string(), scope);
        if let Some(def) = self.names.get(&key) {
            return Some(def.clone());
        }
        let def = match self.reference_text(formula, None) {
            Some(area) => Some(NameDef::Area(area)),
            None => {
                let body = formula.strip_prefix('=').unwrap_or(formula);
                let sheet = scope
                    .and_then(|s| self.model.workbook.worksheets.get(s as usize))
                    .or(self.model.workbook.worksheets.first())
                    .map_or_else(|| "Sheet1".to_string(), |w| w.get_name());
                let context = CellReferenceRC {
                    sheet,
                    row: 1,
                    column: 1,
                };
                match self.parser.parse(body, &context) {
                    Node::WrongReferenceKind { .. }
                    | Node::WrongRangeKind { .. }
                    | Node::ParseErrorKind { .. } => None,
                    node => Some(NameDef::Expr(Arc::new(node))),
                }
            }
        };
        if let Some(def) = &def {
            self.names.insert(key, def.clone());
        }
        def
    }

    /// Walks the stored formula at `key` into `sink`.
    fn formula(&mut self, node: &Node, key: Key, sink: &mut Sink) {
        let ctx = Ctx {
            sheet: key.0,
            row: key.1,
            col: key.2,
        };
        self.eval(node, ctx, sink, false);
    }

    fn sheet_name(&self, sheet: u32) -> String {
        self.model.workbook.worksheets[sheet as usize].get_name()
    }

    /// Whether a decision whose deciding arguments read `reads` holds for the
    /// evaluation that produced the committed values. A read of the cell's own
    /// cycle may have seen an unfinished value there, and a `#CIRC!` value
    /// depends on where the evaluator entered a cycle.
    fn trusted(&self, cell: Key, reads: &[Key]) -> bool {
        let cycle = self.cycles.get(&cell);
        reads.iter().all(|k| {
            !matches!(self.values.get(k), Some(CellValue::Error(e)) if e == "#CIRC!")
                && (cycle.is_none() || self.cycles.get(k) != cycle)
        })
    }

    /// The range upstream's spill operator gives for `anchor`
    /// (`Worksheet::get_cell_spill`): an array formula's extent, a scalar
    /// formula as a one-cell source, and nothing (`#REF!`) for any other cell.
    fn spill_range(&self, anchor: Rect) -> Option<Rect> {
        let ws = self.model.workbook.worksheets.get(anchor.sheet as usize)?;
        match ws.cell(anchor.r1, anchor.c1).as_deref() {
            Some(Cell::ArrayFormula { r: (w, h), .. }) => Rect::new(
                anchor.sheet,
                anchor.r1,
                anchor.c1,
                anchor.r1 + h - 1,
                anchor.c1 + w - 1,
            ),
            Some(Cell::CellFormula { .. }) => Some(anchor),
            _ => None,
        }
    }

    fn circular(&self, key: Key) -> bool {
        matches!(self.values.get(&key), Some(CellValue::Error(e)) if e == "#CIRC!")
    }

    // ---- probes ----------------------------------------------------------

    /// `node` as a probe subexpression at `ctx`: every nested `INDIRECT` is
    /// replaced by what it resolved to (on a scratch sheet, unqualified text
    /// would name that sheet), formula names are inlined for the same reason
    /// and a spill operator over a committed formula becomes its range.
    ///
    /// A replacement must give what the original gives *and* keep what a
    /// consumer inspects in the syntax: upstream `ISREF` looks at the kind
    /// of node, `SUBTOTAL` skips nested SUBTOTAL calls, several aggregates
    /// treat a `ReferenceKind` argument apart. Where it cannot, the probe is
    /// unfaithful. So is a probe whose answer depends on formula identity,
    /// which the frozen copy erases (SUBTOTAL over a cell whose formula is a
    /// SUBTOTAL call; ISFORMULA, FORMULATEXT and CELL are always unfaithful).
    fn translate(&mut self, node: &Node, ctx: Ctx) -> Result<Node, Bad> {
        use Node::*;
        let boxed = |this: &mut Self, n: &Node| this.translate(n, ctx).map(Box::new);
        Ok(match node {
            FunctionKind { kind, args } => match self.functions.of(node) {
                Fun::Indirect => {
                    let s = site(ctx, node);
                    return match self.targets.get(&s) {
                        Some(Target::Area(r)) => Ok(r.node(self.sheet_name(r.sheet))),
                        Some(Target::Error(e)) => Ok(ErrorKind(e.clone())),
                        Some(Target::Candidates { .. } | Target::Unknown) => Err(Bad::Unfaithful),
                        None if self.answers.contains_key(&s) => Err(Bad::Unfaithful),
                        None => Err(Bad::Defer),
                    };
                }
                Fun::Unfaithful => return Err(Bad::Unfaithful),
                Fun::Subtotal if !self.subtotals.is_empty() => return Err(Bad::Unfaithful),
                Fun::IsRef if args.len() == 1 => {
                    let arg = if self.inspected_only(&args[0]) {
                        // Upstream never evaluates it: its kind is the answer.
                        args[0].clone()
                    } else {
                        let translated = self.translate(&args[0], ctx)?;
                        if translated != args[0] {
                            return Err(Bad::Unfaithful);
                        }
                        translated
                    };
                    FunctionKind {
                        kind: kind.clone(),
                        args: vec![arg],
                    }
                }
                _ => FunctionKind {
                    kind: kind.clone(),
                    args: self.translate_all(args, ctx)?,
                },
            },
            DefinedNameKind { formula, scope, .. } => match self.name(formula, *scope) {
                Some(NameDef::Expr(expr)) => {
                    let syntactic = match expr.as_ref() {
                        ReferenceKind { .. }
                        | RangeKind { .. }
                        | OpUnionKind(_)
                        | OpIntersectKind { .. } => true,
                        f @ FunctionKind { .. } => self.functions.of(f) == Fun::Subtotal,
                        _ => false,
                    };
                    if syntactic {
                        return Err(Bad::Unfaithful);
                    }
                    return self.translate(&expr, ctx);
                }
                _ => node.clone(),
            },
            SpillRangeOperator { child } => {
                let anchor = match child.as_ref() {
                    ReferenceKind { .. } | RangeKind { .. } => {
                        match self.area(child, ctx, &mut Sink::default(), false) {
                            Ref::Area { rect: Some(r), .. } if r.single() => r,
                            _ => return Err(Bad::Unfaithful),
                        }
                    }
                    _ => return Err(Bad::Unfaithful),
                };
                // Upstream evaluates the anchor first and fails on #CIRC!.
                if self.circular((anchor.sheet, anchor.r1, anchor.c1)) {
                    return Err(Bad::Unfaithful);
                }
                match self.spill_range(anchor) {
                    Some(range) => range.node(self.sheet_name(range.sheet)),
                    None => node.clone(),
                }
            }
            NamedVariableKind { .. }
            | LambdaDefKind { .. }
            | LambdaCallKind { .. }
            | NamedFunctionKind { .. }
            | TableNameKind(_) => return Err(Bad::Unfaithful),
            OpRangeKind { left, right } => OpRangeKind {
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            OpIntersectKind { left, right } => OpIntersectKind {
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            OpConcatenateKind { left, right } => OpConcatenateKind {
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            OpPowerKind { left, right } => OpPowerKind {
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            OpSumKind { kind, left, right } => OpSumKind {
                kind: kind.clone(),
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            OpProductKind { kind, left, right } => OpProductKind {
                kind: kind.clone(),
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            CompareKind { kind, left, right } => CompareKind {
                kind: kind.clone(),
                left: boxed(self, left)?,
                right: boxed(self, right)?,
            },
            UnaryKind { kind, right } => UnaryKind {
                kind: kind.clone(),
                right: boxed(self, right)?,
            },
            ImplicitIntersection { automatic, child } => ImplicitIntersection {
                automatic: *automatic,
                child: boxed(self, child)?,
            },
            OpUnionKind(parts) => OpUnionKind(self.translate_all(parts, ctx)?),
            _ => node.clone(),
        })
    }

    fn translate_all(&mut self, nodes: &[Node], ctx: Ctx) -> Result<Vec<Node>, Bad> {
        nodes.iter().map(|n| self.translate(n, ctx)).collect()
    }

    /// Whether upstream `ISREF` answers for `node` from its kind alone,
    /// without evaluating it (`gives_reference` in upstream information
    /// functions): everything except names, variables, intersections,
    /// unions and `INDEX`.
    fn inspected_only(&self, node: &Node) -> bool {
        match node {
            Node::DefinedNameKind { .. }
            | Node::NamedVariableKind { .. }
            | Node::OpIntersectKind { .. }
            | Node::OpUnionKind(_) => false,
            Node::FunctionKind { .. } => self.functions.of(node) != Fun::Index,
            _ => true,
        }
    }

    /// The values an argument of a dynamic reference can take, as probe
    /// subexpressions, when [`Resolver::translate`] cannot give the one it
    /// takes: a selector whose decision IronCalc cannot reproduce (a volatile
    /// predicate, say) becomes each of the values it can return, and a
    /// nested reference with candidate targets each of those targets.
    ///
    /// The selector's error results (an error predicate, an index out of
    /// range) are left out. That only drops destinations when every
    /// enclosing expression up to the reference passes an error through to
    /// it, so a variant is only taken under operators and other enumerated
    /// selectors: `carry`. Anything else that cannot be translated has no
    /// enumerable set of values.
    fn variants(&mut self, node: &Node, ctx: Ctx, carry: bool) -> Result<Vec<Node>, Bad> {
        use Node::*;
        match self.translate(node, ctx) {
            Ok(n) => return Ok(vec![n]),
            Err(Bad::Defer) => return Err(Bad::Defer),
            Err(Bad::Unfaithful) => {}
        }
        if !carry {
            return Err(Bad::Unfaithful);
        }
        let pair = |this: &mut Self, l: &Node, r: &Node, make: &dyn Fn(Node, Node) -> Node| {
            let ls = this.variants(l, ctx, true)?;
            let rs = this.variants(r, ctx, true)?;
            if ls.len() * rs.len() > MAX_VARIANTS {
                return Err(Bad::Unfaithful);
            }
            Ok(ls
                .iter()
                .flat_map(|a| rs.iter().map(move |b| make(a.clone(), b.clone())))
                .collect())
        };
        match node {
            FunctionKind { args, .. } => {
                let fun = self.functions.of(node);
                let len = args.len();
                let arms: Vec<usize> = match fun {
                    Fun::If if (2..=3).contains(&len) => (1..len).collect(),
                    Fun::Choose if len >= 2 => (1..len).collect(),
                    Fun::IfError | Fun::IfNa if len == 2 => vec![0, 1],
                    Fun::Switch if len >= 3 => {
                        let mut arms: Vec<usize> = (0..(len - 1) / 2).map(|k| 2 * k + 2).collect();
                        if len.is_multiple_of(2) {
                            arms.push(len - 1);
                        }
                        arms
                    }
                    Fun::Ifs if len >= 2 && len.is_multiple_of(2) => {
                        (0..len / 2).map(|k| 2 * k + 1).collect()
                    }
                    Fun::Indirect => {
                        return match self.targets.get(&site(ctx, node)) {
                            Some(Target::Candidates { rects, .. }) => Ok(rects
                                .iter()
                                .map(|r| r.node(self.sheet_name(r.sheet)))
                                .collect()),
                            _ => Err(Bad::Unfaithful),
                        };
                    }
                    _ => return Err(Bad::Unfaithful),
                };
                let mut out = Vec::new();
                for i in arms {
                    out.extend(self.variants(&args[i], ctx, true)?);
                    if out.len() > MAX_VARIANTS {
                        return Err(Bad::Unfaithful);
                    }
                }
                if fun == Fun::If && len == 2 {
                    out.push(BooleanKind(false));
                }
                Ok(out)
            }
            DefinedNameKind { formula, scope, .. } => match self.name(formula, *scope) {
                Some(NameDef::Expr(expr)) => self.variants(&expr, ctx, true),
                _ => Err(Bad::Unfaithful),
            },
            OpSumKind { kind, left, right } => pair(self, left, right, &|l, r| OpSumKind {
                kind: kind.clone(),
                left: Box::new(l),
                right: Box::new(r),
            }),
            OpProductKind { kind, left, right } => pair(self, left, right, &|l, r| OpProductKind {
                kind: kind.clone(),
                left: Box::new(l),
                right: Box::new(r),
            }),
            CompareKind { kind, left, right } => pair(self, left, right, &|l, r| CompareKind {
                kind: kind.clone(),
                left: Box::new(l),
                right: Box::new(r),
            }),
            OpPowerKind { left, right } => pair(self, left, right, &|l, r| OpPowerKind {
                left: Box::new(l),
                right: Box::new(r),
            }),
            OpConcatenateKind { left, right } => {
                pair(self, left, right, &|l, r| OpConcatenateKind {
                    left: Box::new(l),
                    right: Box::new(r),
                })
            }
            OpRangeKind { left, right } => pair(self, left, right, &|l, r| OpRangeKind {
                left: Box::new(l),
                right: Box::new(r),
            }),
            UnaryKind { kind, right } => Ok(self
                .variants(right, ctx, true)?
                .into_iter()
                .map(|r| UnaryKind {
                    kind: kind.clone(),
                    right: Box::new(r),
                })
                .collect()),
            _ => Err(Bad::Unfaithful),
        }
    }

    /// The probes that let IronCalc answer for the call `node` of `fun`.
    fn probes(&mut self, fun: Fun, node: &Node, args: &[Node], ctx: Ctx) -> Result<Vec<Node>, Bad> {
        let a = self.translate_all(args, ctx)?;
        self.probes_of(fun, node, a)
    }

    /// One set of probes per variant of the arguments of a dynamic reference
    /// that cannot be translated as it is, see [`Resolver::variants`].
    fn variant_probes(
        &mut self,
        fun: Fun,
        node: &Node,
        args: &[Node],
        ctx: Ctx,
    ) -> Result<Vec<Vec<Node>>, Bad> {
        let mut sets: Vec<Vec<Node>> = vec![Vec::new()];
        for arg in args {
            let values = self.variants(arg, ctx, true)?;
            if sets.len() * values.len() > MAX_VARIANTS {
                return Err(Bad::Unfaithful);
            }
            sets = sets
                .iter()
                .flat_map(|set| {
                    values.iter().map(move |v| {
                        let mut set = set.clone();
                        set.push(v.clone());
                        set
                    })
                })
                .collect();
        }
        sets.into_iter()
            .map(|a| self.probes_of(fun, node, a))
            .collect()
    }

    /// The probes for the call `node` of `fun` with translated arguments.
    fn probes_of(&self, fun: Fun, node: &Node, a: Vec<Node>) -> Result<Vec<Node>, Bad> {
        use Make::*;
        let f = &self.functions;
        let call = |m: Make, args: Vec<Node>| f.call(m, args).ok_or(Bad::Unfaithful);
        let type_is = |x: &Node, code: f64| -> Result<Node, Bad> {
            Ok(equals(call(Type, vec![x.clone()])?, num(code)))
        };
        let probes = match fun {
            // 0: array predicate (both arms), 1/2: the arm, an error: neither.
            Fun::If => vec![call(
                If,
                vec![
                    type_is(&a[0], 64.0)?,
                    num(0.0),
                    call(If, vec![a[0].clone(), num(1.0), num(2.0)])?,
                ],
            )?],
            // 0: array index, k: the k-th value, an error: none.
            Fun::Choose => {
                let mut choose = vec![a[0].clone()];
                choose.extend((1..a.len()).map(|k| num(k as f64)));
                vec![call(
                    If,
                    vec![type_is(&a[0], 64.0)?, num(0.0), call(Choose, choose)?],
                )?]
            }
            // 0: array value, 1: passes through, 2: the fallback runs.
            Fun::IfError => vec![call(
                If,
                vec![
                    type_is(&a[0], 64.0)?,
                    num(0.0),
                    call(If, vec![type_is(&a[0], 16.0)?, num(2.0), num(1.0)])?,
                ],
            )?],
            // As IFERROR; an unhandled error passes through as itself.
            Fun::IfNa => vec![call(
                If,
                vec![
                    type_is(&a[0], 64.0)?,
                    num(0.0),
                    call(
                        If,
                        vec![
                            type_is(&a[0], 16.0)?,
                            call(IfNa, vec![a[0].clone(), num(2.0)])?,
                            num(1.0),
                        ],
                    )?,
                ],
            )?],
            // Per case: -1 the subject is an error, -2 this case is, 1 match, 0 not.
            Fun::Switch => {
                let cases = (a.len() - 1) / 2;
                let mut out = Vec::with_capacity(cases);
                for k in 0..cases {
                    let case = &a[2 * k + 1];
                    out.push(call(
                        If,
                        vec![
                            type_is(&a[0], 16.0)?,
                            num(-1.0),
                            call(
                                If,
                                vec![
                                    type_is(case, 16.0)?,
                                    num(-2.0),
                                    call(
                                        Switch,
                                        vec![a[0].clone(), case.clone(), num(1.0), num(0.0)],
                                    )?,
                                ],
                            )?,
                        ],
                    )?);
                }
                out
            }
            // Per condition: 1 true, 0 false, an error stops, -9 an array.
            Fun::Ifs => (0..a.len() / 2)
                .map(|k| {
                    call(
                        If,
                        vec![
                            type_is(&a[2 * k], 64.0)?,
                            num(-9.0),
                            call(
                                Ifs,
                                vec![
                                    a[2 * k].clone(),
                                    num(1.0),
                                    Node::BooleanKind(true),
                                    num(0.0),
                                ],
                            )?,
                        ],
                    )
                })
                .collect::<Result<_, _>>()?,
            Fun::Indirect | Fun::Offset => {
                let Node::FunctionKind { kind, .. } = node else {
                    return Err(Bad::Unfaithful);
                };
                let x = Node::FunctionKind {
                    kind: kind.clone(),
                    args: a.clone(),
                };
                // ROWS fails exactly when the reference does, and reads no
                // value: TYPE would read a one-cell reference's value.
                let rows = call(Rows, vec![x.clone()])?;
                let mut out = vec![
                    call(
                        If,
                        vec![
                            type_is(&rows, 16.0)?,
                            rows.clone(),
                            call(Min, vec![call(Row, vec![x.clone()])?])?,
                        ],
                    )?,
                    call(Min, vec![call(Column, vec![x.clone()])?])?,
                    rows,
                    call(Columns, vec![x.clone()])?,
                    // Upstream names the sheet the reference is on.
                    call(
                        Cell,
                        vec![Node::StringKind("filename".to_string()), x.clone()],
                    )?,
                ];
                if fun == Fun::Indirect {
                    // INDIRECT's own conversion of its text (`get_string`):
                    // when it fails, the mode argument is never read.
                    out.push(call(Hyperlink, vec![a[0].clone()])?);
                } else {
                    // Which offset or dimension stops OFFSET first.
                    for arg in &a[1..] {
                        out.push(call(Type, vec![call(Abs, vec![arg.clone()])?])?);
                    }
                }
                out
            }
            _ => return Err(Bad::Unfaithful),
        };
        Ok(probes)
    }

    /// In plan mode, asks for the probes of a site that has no answer yet.
    fn request(&mut self, fun: Fun, node: &Node, args: &[Node], ctx: Ctx) {
        if self.mode != Mode::Plan {
            return;
        }
        let s = site(ctx, node);
        if self.answers.contains_key(&s) || self.plan.pending.iter().any(|p| p.site == s) {
            return;
        }
        let ask = |sets, variants| Ask {
            site: s,
            ctx,
            fun,
            sets,
            variants,
        };
        let dynamic = matches!(fun, Fun::Indirect | Fun::Offset);
        match self.probes(fun, node, args, ctx) {
            Ok(probes) => self.plan.pending.push(ask(vec![probes], false)),
            Err(Bad::Defer) => self.plan.deferred += 1,
            Err(Bad::Unfaithful) if dynamic => match self.variant_probes(fun, node, args, ctx) {
                Ok(sets) => self.plan.pending.push(ask(sets, true)),
                Err(Bad::Defer) => self.plan.deferred += 1,
                Err(Bad::Unfaithful) => {
                    self.answers.insert(s, None);
                    self.targets.insert(s, Target::Unknown);
                }
            },
            Err(Bad::Unfaithful) => {
                self.answers.insert(s, None);
            }
        }
    }

    fn answer(&self, ctx: Ctx, node: &Node) -> Option<&[Pv]> {
        self.answers.get(&site(ctx, node))?.as_deref()
    }

    /// The real sheet IronCalc's `CELL("filename", x)` answer names. The
    /// scratch sheet a probe was planted on stands for the formula's own
    /// sheet: only unqualified `INDIRECT` text resolves there, as it
    /// resolves to the formula's sheet in the workbook. Text that itself
    /// names a scratch sheet (no real sheet can be so named) is not read.
    fn answered_sheet(&self, ctx: Ctx, fun: Fun, answers: &[Pv]) -> Option<u32> {
        let Some(Pv::Text(text)) = answers.get(4) else {
            return None;
        };
        let name = text.strip_prefix(&format!("[{}.xlsx]", self.model.workbook.name))?;
        let sheets = &self.model.workbook.worksheets;
        if let Some(i) = sheets.iter().position(|w| w.name == name) {
            return Some(i as u32);
        }
        match answers.get(5) {
            Some(Pv::Text(t))
                if fun == Fun::Indirect
                    && Scratch::is_scratch_name(name)
                    && !Scratch::mentions_scratch(t) =>
            {
                Some(ctx.sheet)
            }
            _ => None,
        }
    }

    /// Where a dynamic reference's probes say it resolved: `Some(None)` for
    /// an error, `None` when the answers cannot be read.
    fn answered_rect(&self, ctx: Ctx, fun: Fun, answers: &[Pv]) -> Option<Option<Rect>> {
        if let Some(Pv::Err(..)) = answers.get(2) {
            return Some(None);
        }
        let n = |i: usize| match answers.get(i) {
            Some(Pv::Num(n)) if n.fract() == 0.0 => Some(*n as i32),
            _ => None,
        };
        let (row, col, h, w) = (n(0)?, n(1)?, n(2)?, n(3)?);
        let sheet = self.answered_sheet(ctx, fun, answers)?;
        Some(Some(Rect::new(sheet, row, col, row + h - 1, col + w - 1)?))
    }

    /// Where an `INDIRECT` resolved.
    fn indirect_target(&self, ctx: Ctx, answers: &[Pv]) -> Target {
        match (
            self.answered_rect(ctx, Fun::Indirect, answers),
            answers.get(2),
        ) {
            (Some(Some(rect)), _) => Target::Area(rect),
            (Some(None), Some(Pv::Err(e, _))) => Target::Error(e.clone()),
            _ => Target::Unknown,
        }
    }

    /// Every destination of a dynamic reference over the variants of its
    /// arguments; `Unknown` if some variant's answers cannot be read.
    fn candidates(&self, ctx: Ctx, fun: Fun, variants: &[Vec<Pv>]) -> Target {
        let mut rects = Vec::new();
        let (mut read, mut unread) = (false, false);
        for answers in variants {
            match self.answered_rect(ctx, fun, answers) {
                None => return Target::Unknown,
                Some(rect) => rects.extend(rect),
            }
            if matches!(answers.get(5), Some(Pv::Err(..))) {
                unread = true;
            } else {
                read = true;
            }
        }
        rects.sort_unstable();
        rects.dedup();
        let mode = match (read, unread) {
            (true, true) => None,
            (r, _) => Some(r),
        };
        Target::Candidates { rects, mode }
    }

    /// The arguments IronCalc evaluates for the selector call `node`, from
    /// its probes, or `None` when there is no usable answer.
    fn decide(&self, fun: Fun, node: &Node, len: usize, ctx: Ctx) -> Option<Vec<usize>> {
        let a = self.answer(ctx, node)?;
        let int = |v: &Pv| match v {
            Pv::Num(n) if n.fract() == 0.0 => Some(*n as i64),
            _ => None,
        };
        match fun {
            Fun::If => match (&a[0], int(&a[0])) {
                (Pv::Err(..), _) => Some(vec![0]),
                (_, Some(0)) => Some((0..len).collect()),
                (_, Some(1)) => Some(vec![0, 1]),
                (_, Some(2)) => Some(if len == 3 { vec![0, 2] } else { vec![0] }),
                _ => None,
            },
            Fun::Choose => match (&a[0], int(&a[0])) {
                (Pv::Err(..), _) => Some(vec![0]),
                (_, Some(k)) if k >= 1 && (k as usize) < len => Some(vec![0, k as usize]),
                _ => None,
            },
            Fun::IfError | Fun::IfNa => match (&a[0], int(&a[0])) {
                (Pv::Err(..), _) | (_, Some(1)) => Some(vec![0]),
                (_, Some(0 | 2)) => Some(vec![0, 1]),
                _ => None,
            },
            Fun::Switch => {
                let mut taken = vec![0];
                for (k, v) in a.iter().enumerate() {
                    match int(v) {
                        Some(-1) => return Some(vec![0]),
                        Some(-2) => {
                            taken.push(2 * k + 1);
                            return Some(taken);
                        }
                        Some(1) => {
                            taken.extend([2 * k + 1, 2 * k + 2]);
                            return Some(taken);
                        }
                        Some(0) => taken.push(2 * k + 1),
                        _ => return None,
                    }
                }
                if len.is_multiple_of(2) {
                    taken.push(len - 1);
                }
                Some(taken)
            }
            Fun::Ifs => {
                let mut taken = Vec::new();
                for (k, v) in a.iter().enumerate() {
                    taken.push(2 * k);
                    match (v, int(v)) {
                        (Pv::Err(..), _) => return Some(taken),
                        (_, Some(1)) => {
                            taken.push(2 * k + 1);
                            return Some(taken);
                        }
                        (_, Some(0)) => {}
                        _ => return None,
                    }
                }
                Some(taken)
            }
            _ => None,
        }
    }

    // ---- the walk --------------------------------------------------------

    fn area(&mut self, node: &Node, ctx: Ctx, out: &mut Sink, possible: bool) -> Ref {
        let area = |rect| Ref::Area {
            rect,
            possible: false,
        };
        match node {
            Node::ReferenceKind {
                sheet_index,
                absolute_row,
                absolute_column,
                row,
                column,
                ..
            } => {
                let r = if *absolute_row { *row } else { row + ctx.row };
                let c = if *absolute_column {
                    *column
                } else {
                    column + ctx.col
                };
                area(Rect::new(*sheet_index, r, c, r, c))
            }
            Node::RangeKind {
                sheet_index,
                absolute_row1,
                absolute_column1,
                row1,
                column1,
                absolute_row2,
                absolute_column2,
                row2,
                column2,
                ..
            } => {
                let at =
                    |absolute: bool, n: i32, origin: i32| if absolute { n } else { n + origin };
                area(Rect::new(
                    *sheet_index,
                    at(*absolute_row1, *row1, ctx.row),
                    at(*absolute_column1, *column1, ctx.col),
                    at(*absolute_row2, *row2, ctx.row),
                    at(*absolute_column2, *column2, ctx.col),
                ))
            }
            Node::WrongReferenceKind { .. } | Node::WrongRangeKind { .. } => area(None),
            Node::OpRangeKind { left, right } | Node::OpIntersectKind { left, right } => {
                let a = self.endpoint(left, ctx, out, possible);
                let b = self.endpoint(right, ctx, out, possible);
                let range = matches!(node, Node::OpRangeKind { .. });
                let combine = |a: Option<Rect>, b: Option<Rect>| match (a, b) {
                    (Some(a), Some(b)) if a.sheet == b.sheet => {
                        if range {
                            Rect::new(a.sheet, a.r1, a.c1, b.r2, b.c2)
                        } else {
                            let (r1, c1) = (a.r1.max(b.r1), a.c1.max(b.c1));
                            let (r2, c2) = (a.r2.min(b.r2), a.c2.min(b.c2));
                            if r1 <= r2 && c1 <= c2 {
                                Rect::new(a.sheet, r1, c1, r2, c2)
                            } else {
                                None
                            }
                        }
                    }
                    _ => None,
                };
                match (a, b) {
                    (Some((xs, pa, false)), Some((ys, pb, false))) => Ref::Area {
                        rect: combine(xs[0], ys[0]),
                        possible: pa || pb,
                    },
                    (Some((xs, ..)), Some((ys, ..))) => Ref::Candidates(
                        xs.iter()
                            .flat_map(|x| ys.iter().filter_map(move |y| combine(*x, *y)))
                            .collect(),
                    ),
                    _ => Ref::Unknown,
                }
            }
            Node::DefinedNameKind { formula, scope, .. } => match self.name(formula, *scope) {
                Some(NameDef::Area(rect)) => area(rect),
                Some(NameDef::Expr(expr)) => self.area(&expr, ctx, out, possible),
                None => area(None),
            },
            Node::ImplicitIntersection { child, .. } => {
                match self.area(child, ctx, out, possible) {
                    Ref::Area {
                        rect: Some(r),
                        possible,
                    } => Ref::Area {
                        rect: intersect(r, ctx),
                        possible,
                    },
                    Ref::Candidates(rects) => Ref::Candidates(
                        rects
                            .into_iter()
                            .filter_map(|r| intersect(r, ctx))
                            .collect(),
                    ),
                    other => other,
                }
            }
            Node::SpillRangeOperator { child } => match self.area(child, ctx, out, possible) {
                Ref::Area {
                    rect: Some(r),
                    possible,
                } if r.single() => Ref::Area {
                    rect: self.spill_range(r),
                    possible,
                },
                Ref::Area { possible, .. } => Ref::Area {
                    rect: None,
                    possible,
                },
                Ref::Candidates(rects) => Ref::Candidates(
                    rects
                        .into_iter()
                        .filter(|r| r.single())
                        .filter_map(|r| self.spill_range(r))
                        .collect(),
                ),
                other => other,
            },
            Node::FunctionKind { args, .. } => match self.functions.of(node) {
                Fun::Indirect => self.indirect(node, args, ctx, out, possible),
                Fun::Offset => self.offset(node, args, ctx, out, possible),
                Fun::Choose => self.choose_area(node, args, ctx, out, possible),
                _ => Ref::No,
            },
            _ => Ref::No,
        }
    }

    /// One end of a range or intersection operator: its rectangle (or its
    /// candidates), whether it is only possible and whether it has
    /// candidates, or `None` when it is unknown. An expression that is not
    /// a reference still contributes its reads.
    #[allow(clippy::type_complexity)]
    fn endpoint(
        &mut self,
        node: &Node,
        ctx: Ctx,
        out: &mut Sink,
        possible: bool,
    ) -> Option<(Vec<Option<Rect>>, bool, bool)> {
        match self.area(node, ctx, out, possible) {
            Ref::Area { rect, possible } => Some((vec![rect], possible, false)),
            Ref::Candidates(rects) => Some((rects.into_iter().map(Some).collect(), true, true)),
            Ref::No => {
                self.eval(node, ctx, out, possible);
                Some((vec![None], false, false))
            }
            Ref::Unknown => None,
        }
    }

    /// CHOOSE returns its selected argument as a reference when that argument
    /// is one. Otherwise it is a value, see [`Resolver::select`].
    fn choose_area(
        &mut self,
        node: &Node,
        args: &[Node],
        ctx: Ctx,
        out: &mut Sink,
        possible: bool,
    ) -> Ref {
        if args.len() < 2 || self.mode != Mode::Exact {
            return Ref::No;
        }
        let Some(&[_, k]) = self.decide(Fun::Choose, node, args.len(), ctx).as_deref() else {
            return Ref::No;
        };
        let mut index = Sink::default();
        self.eval(&args[0], ctx, &mut index, false);
        let trusted = index.possible.is_empty()
            && !index.approximate
            && self.trusted(ctx.key(), &index.reads);
        let mut arm = Sink::default();
        let result = match self.area(&args[k], ctx, &mut arm, possible) {
            Ref::No => return Ref::No,
            Ref::Area { rect, possible: p } => Ref::Area {
                rect,
                possible: p || !trusted,
            },
            other => other,
        };
        out.merge(index, possible);
        out.merge(arm, possible || !trusted);
        result
    }

    /// `INDIRECT`: the inputs of its text, and the cells IronCalc resolved
    /// the text to.
    fn indirect(
        &mut self,
        node: &Node,
        args: &[Node],
        ctx: Ctx,
        out: &mut Sink,
        possible: bool,
    ) -> Ref {
        if args.is_empty() || args.len() > 2 {
            return Ref::Area {
                rect: None,
                possible,
            };
        }
        self.request(Fun::Indirect, node, args, ctx);
        let mut inputs = Sink::default();
        self.eval(&args[0], ctx, &mut inputs, false);
        let target = self.targets.get(&site(ctx, node)).cloned();
        // Upstream converts the text first and returns its error before it
        // reads the mode argument.
        let mode = match (&target, self.answer(ctx, node).and_then(|a| a.get(5))) {
            (Some(Target::Candidates { mode, .. }), _) => *mode,
            (_, Some(Pv::Err(..))) => Some(false),
            (_, Some(_)) => Some(true),
            _ if self.mode != Mode::Exact => Some(true),
            _ => None,
        };
        if args.len() == 2 {
            match mode {
                Some(true) => self.eval(&args[1], ctx, &mut inputs, false),
                Some(false) => {}
                None => self.eval(&args[1], ctx, &mut inputs, true),
            }
        }
        let trusted = self.mode != Mode::Exact
            || (inputs.possible.is_empty()
                && !inputs.approximate
                && self.trusted(ctx.key(), &inputs.reads));
        out.merge(inputs, possible);
        match target {
            Some(Target::Area(rect)) => Ref::Area {
                rect: Some(rect),
                possible: possible || !trusted,
            },
            Some(Target::Error(_)) => Ref::Area {
                rect: None,
                possible,
            },
            Some(Target::Candidates { rects, .. }) => Ref::Candidates(rects),
            _ if self.mode == Mode::Plan => Ref::Area {
                rect: None,
                possible,
            },
            _ => Ref::Unknown,
        }
    }

    /// `OFFSET`: the base supplies coordinates only; offsets and dimensions
    /// are read until the first one IronCalc rejects; the rectangle is the
    /// one IronCalc computed, on the base's sheet.
    fn offset(
        &mut self,
        node: &Node,
        args: &[Node],
        ctx: Ctx,
        out: &mut Sink,
        possible: bool,
    ) -> Ref {
        if !(3..=5).contains(&args.len()) {
            return Ref::Area {
                rect: None,
                possible,
            };
        }
        self.request(Fun::Offset, node, args, ctx);
        let mut inputs = Sink::default();
        let base = match self.area(&args[0], ctx, &mut inputs, false) {
            Ref::Area { rect, possible: p } => Some((rect, p)),
            Ref::No => {
                self.eval(&args[0], ctx, &mut inputs, false);
                Some((None, false))
            }
            Ref::Candidates(_) | Ref::Unknown => None,
        };
        if let Some(Target::Candidates { rects, .. }) = self.targets.get(&site(ctx, node)).cloned()
        {
            // Which offsets and dimensions IronCalc reads depends on the
            // variant: every one is possible.
            for arg in &args[1..] {
                self.eval(arg, ctx, &mut inputs, true);
            }
            out.merge(inputs, possible);
            return Ref::Candidates(rects);
        }
        let answers = self.answer(ctx, node).map(|a| a.to_vec());
        let int = |v: Option<&Pv>| match v {
            Some(Pv::Num(n)) if n.fract() == 0.0 => Some(*n as i32),
            _ => None,
        };
        let mut result = Ref::Unknown;
        let mut dims = &args[1..];
        let mut unsure = false;
        if let Some(a) = answers.as_deref() {
            match (&a[0], base) {
                (Pv::Err(..), Some((None, _))) => {
                    dims = &[];
                    result = Ref::Area {
                        rect: None,
                        possible,
                    };
                }
                (Pv::Err(..), Some((Some(_), _))) => {
                    result = Ref::Area {
                        rect: None,
                        possible,
                    };
                    let mut stop = dims.len();
                    for (k, v) in a[5..].iter().enumerate() {
                        match int(Some(v)) {
                            Some(16) => {
                                stop = k + 1;
                                break;
                            }
                            Some(1 | 2 | 4) => {}
                            _ => {
                                unsure = true;
                                break;
                            }
                        }
                    }
                    if !unsure {
                        dims = &dims[..stop];
                    }
                }
                (_, Some((Some(b), p))) => {
                    if let (Some(row), Some(col), Some(h), Some(w)) =
                        (int(a.first()), int(a.get(1)), int(a.get(2)), int(a.get(3)))
                    {
                        if let Some(rect) = Rect::new(b.sheet, row, col, row + h - 1, col + w - 1) {
                            result = Ref::Area {
                                rect: Some(rect),
                                possible: p,
                            };
                        }
                    }
                }
                _ => {}
            }
        } else if self.mode == Mode::Plan {
            result = Ref::Area {
                rect: None,
                possible,
            };
        } else {
            // No answer: which offsets IronCalc reads is not known.
            unsure = true;
        }
        let mut rest = Sink::default();
        for arg in dims {
            self.eval(arg, ctx, &mut rest, false);
        }
        let trusted = self.mode != Mode::Exact
            || (inputs.possible.is_empty()
                && rest.possible.is_empty()
                && !inputs.approximate
                && !rest.approximate
                && self.trusted(ctx.key(), &inputs.reads)
                && self.trusted(ctx.key(), &rest.reads));
        out.merge(inputs, possible);
        out.merge(rest, possible || unsure);
        match result {
            Ref::Area { rect, possible: p } => Ref::Area {
                rect,
                possible: possible || p || !trusted,
            },
            other => other,
        }
    }

    /// Consumes `node` as a value: adds the cells it reads to `out`, as
    /// possible reads when `possible`, and the rectangles of active `SUM`
    /// arguments to the sums.
    fn eval(&mut self, node: &Node, ctx: Ctx, out: &mut Sink, possible: bool) {
        match self.area(node, ctx, out, possible) {
            Ref::Area { rect, possible: p } => {
                if let Some(r) = rect {
                    out.take(r, possible || p);
                }
                return;
            }
            Ref::Candidates(rects) => {
                for r in rects {
                    out.take(r, true);
                }
                out.approximate = true;
                return;
            }
            Ref::Unknown => {
                out.unknown();
                return;
            }
            Ref::No => {}
        }
        use Node::*;
        match node {
            UnaryKind { right, .. } => self.eval(right, ctx, out, possible),
            OpSumKind { left, right, .. }
            | OpProductKind { left, right, .. }
            | OpPowerKind { left, right }
            | CompareKind { left, right, .. }
            | OpConcatenateKind { left, right } => {
                self.eval(left, ctx, out, possible);
                self.eval(right, ctx, out, possible);
            }
            DefinedNameKind { formula, scope, .. } => {
                if let Some(NameDef::Expr(expr)) = self.name(formula, *scope) {
                    self.eval(&expr, ctx, out, possible);
                }
            }
            FunctionKind { args, .. } => self.function(node, args, ctx, out, possible),
            OpUnionKind(parts) => {
                for part in parts {
                    self.eval(part, ctx, out, possible);
                }
            }
            ImplicitIntersection { child, .. } | SpillRangeOperator { child } => {
                self.eval(child, ctx, out, possible)
            }
            LambdaDefKind { body, .. } => self.eval(body, ctx, out, possible),
            LambdaCallKind { lambda, args } => {
                self.eval(lambda, ctx, out, possible);
                for arg in args {
                    self.eval(arg, ctx, out, possible);
                }
            }
            NamedFunctionKind { args, .. } => {
                for arg in args {
                    self.eval(arg, ctx, out, possible);
                }
            }
            _ => {}
        }
    }

    /// Whether IronCalc rejects this call for its number of arguments, which
    /// it does before evaluating any of them. Asked once per function and
    /// count: the same call over zeros fails with IronCalc's arity message.
    fn rejects_arity(&mut self, node: &Node, args: &[Node]) -> bool {
        let Node::FunctionKind { kind, .. } = node else {
            return false;
        };
        let key = (format!("{kind:?}"), args.len());
        if let Some(answer) = self.arity.get(&key) {
            return *answer == Some(true);
        }
        if self.mode == Mode::Plan && !self.plan.arity.iter().any(|(k, _)| *k == key) {
            let probe = Node::FunctionKind {
                kind: kind.clone(),
                args: vec![num(0.0); args.len()],
            };
            self.plan.arity.push((key, probe));
        }
        false
    }

    fn function(&mut self, node: &Node, args: &[Node], ctx: Ctx, out: &mut Sink, possible: bool) {
        if self.rejects_arity(node, args) {
            return;
        }
        let fun = self.functions.of(node);
        let len = args.len();
        let shaped = match fun {
            Fun::If => (2..=3).contains(&len),
            Fun::Choose => len >= 2,
            Fun::IfError | Fun::IfNa => len == 2,
            Fun::Switch => len >= 3,
            Fun::Ifs => len >= 2 && len.is_multiple_of(2),
            _ => true,
        };
        if !shaped {
            // Not a call the selector probes can describe; IronCalc rejects
            // it unless the arity answer is missing.
            for arg in args {
                self.eval(arg, ctx, out, true);
            }
            return;
        }
        match fun {
            Fun::If | Fun::Choose | Fun::IfError | Fun::IfNa | Fun::Switch | Fun::Ifs => {
                self.select(fun, node, args, ctx, out, possible)
            }
            Fun::Coordinates => {
                for arg in args {
                    if let Ref::No = self.area(arg, ctx, out, possible) {
                        self.eval(arg, ctx, out, possible);
                    }
                }
            }
            // Upstream ISREF evaluates nothing but names, variables,
            // intersections, unions and INDEX; for those it wants a
            // reference, whose coordinates are what it uses.
            Fun::IsRef => {
                for arg in args {
                    if !self.inspected_only(arg) {
                        if let Ref::No = self.area(arg, ctx, out, possible) {
                            self.eval(arg, ctx, out, possible);
                        }
                    }
                }
            }
            // Upstream SUBTOTAL never evaluates an argument that is itself a
            // SUBTOTAL call, and skips each cell whose formula is one.
            Fun::Subtotal => {
                for (i, arg) in args.iter().enumerate() {
                    if i > 0 && self.functions.of(arg) == Fun::Subtotal {
                        continue;
                    }
                    if i == 0 {
                        self.eval(arg, ctx, out, possible);
                        continue;
                    }
                    let mut cells = Sink::default();
                    match self.area(arg, ctx, out, possible) {
                        Ref::No => self.eval(arg, ctx, out, possible),
                        Ref::Area { rect, possible: p } => {
                            if let Some(r) = rect {
                                cells.take(r, possible || p);
                            }
                        }
                        Ref::Candidates(rects) => {
                            for r in rects {
                                cells.take(r, true);
                            }
                            cells.approximate = true;
                        }
                        Ref::Unknown => cells.unknown(),
                    }
                    for list in [&mut cells.reads, &mut cells.possible] {
                        list.retain(|k| !self.subtotals.contains_key(k));
                    }
                    out.merge(cells, false);
                }
            }
            Fun::Criteria(walk) => self.criteria(walk, args, ctx, out, possible),
            _ => {
                for arg in args {
                    self.eval(arg, ctx, out, possible);
                }
            }
        }
    }

    /// A criteria function reads its arguments as authored and, besides,
    /// each following range in the shape of the walked one ([`Walk`]). A
    /// walked whole column or row stops at the used area of its sheet, as
    /// upstream `clip_to_used_area` does. A range argument that is computed
    /// in a way this walk cannot place may be read anywhere.
    fn criteria(&mut self, walk: Walk, args: &[Node], ctx: Ctx, out: &mut Sink, possible: bool) {
        let Some((walked, followers)) = walk.reshaped(args.len()).filter(|(_, f)| !f.is_empty())
        else {
            for arg in args {
                self.eval(arg, ctx, out, possible);
            }
            return;
        };
        // Where each range argument points: its rectangles, and whether
        // they are only possible.
        let mut areas: Vec<Option<(Vec<Rect>, bool)>> = vec![None; args.len()];
        for (i, arg) in args.iter().enumerate() {
            if i != walked && !followers.contains(&i) {
                self.eval(arg, ctx, out, possible);
                continue;
            }
            match self.area(arg, ctx, out, possible) {
                Ref::Area { rect, possible: p } => {
                    if let Some(r) = rect {
                        out.take(r, possible || p);
                    }
                    areas[i] = Some((rect.into_iter().collect(), possible || p));
                }
                Ref::Candidates(rects) => {
                    for r in &rects {
                        out.take(*r, true);
                    }
                    out.approximate = true;
                    areas[i] = Some((rects, true));
                }
                Ref::Unknown => out.unknown(),
                Ref::No => {
                    self.eval(arg, ctx, out, possible);
                    // A call or a local name may return a range.
                    if matches!(
                        arg,
                        Node::FunctionKind { .. }
                            | Node::NamedFunctionKind { .. }
                            | Node::LambdaCallKind { .. }
                            | Node::NamedVariableKind { .. }
                    ) {
                        out.unknown();
                    }
                }
            }
        }
        let Some((shapes, p)) = areas[walked].clone() else {
            return;
        };
        for i in followers {
            let Some((ontos, q)) = &areas[i] else {
                continue;
            };
            for shape in &shapes {
                let mut shape = *shape;
                let whole_rows = shape.r1 == 1 && shape.r2 == LAST_ROW;
                let whole_columns = shape.c1 == 1 && shape.c2 == LAST_COLUMN;
                if whole_rows || whole_columns {
                    let Ok(ws) = self.model.workbook.worksheet(shape.sheet) else {
                        continue;
                    };
                    let used = ws.dimension();
                    if whole_rows {
                        shape.r2 = used.max_row.max(1);
                    }
                    if whole_columns {
                        shape.c2 = used.max_column.max(1);
                    }
                }
                for onto in ontos {
                    if let Some(r) = reshape(shape, *onto) {
                        out.take(r, p || *q);
                    }
                }
            }
        }
    }

    /// A selector reads the arguments IronCalc evaluates. When its answer
    /// is missing or not trusted, the first argument is still read and every
    /// other one is possible.
    fn select(
        &mut self,
        fun: Fun,
        node: &Node,
        args: &[Node],
        ctx: Ctx,
        out: &mut Sink,
        possible: bool,
    ) {
        self.request(fun, node, args, ctx);
        if self.mode != Mode::Exact {
            for arg in args {
                self.eval(arg, ctx, out, possible);
            }
            return;
        }
        let len = args.len();
        if let Some(taken) = self.decide(fun, node, len, ctx) {
            let mut deciding = Sink::default();
            for &i in taken.iter().filter(|i| control(fun, **i, len)) {
                self.eval(&args[i], ctx, &mut deciding, false);
            }
            if deciding.possible.is_empty()
                && !deciding.approximate
                && self.trusted(ctx.key(), &deciding.reads)
            {
                out.merge(deciding, possible);
                for &i in taken.iter().filter(|i| !control(fun, **i, len)) {
                    self.eval(&args[i], ctx, out, possible);
                }
                return;
            }
        }
        self.eval(&args[0], ctx, out, possible);
        for arg in &args[1..] {
            self.eval(arg, ctx, out, true);
        }
    }
}

/// Implicit intersection of a range with the formula's row or column, as
/// upstream `implicit_intersection` computes it: a one-cell range always;
/// else the formula's row is tested first, and a range spanning it must be
/// one column wide, else the column, and a range spanning it must be one row
/// high. A rejected intersection reads nothing.
fn intersect(r: Rect, ctx: Ctx) -> Option<Rect> {
    if r.single() {
        Some(r)
    } else if (r.r1..=r.r2).contains(&ctx.row) {
        (r.c1 == r.c2).then_some(Rect::new(r.sheet, ctx.row, r.c1, ctx.row, r.c1))?
    } else if (r.c1..=r.c2).contains(&ctx.col) {
        (r.r1 == r.r2).then_some(Rect::new(r.sheet, r.r1, ctx.col, r.r1, ctx.col))?
    } else {
        None
    }
}

impl Resolver<'_> {
    /// Notes the cells whose stored formula is a SUBTOTAL call.
    fn note_subtotals(&mut self, formulas: &[(Key, Arc<Node>)]) {
        for (key, node) in formulas {
            if self.functions.of(node) == Fun::Subtotal {
                self.subtotals.insert(*key, ());
            }
        }
    }

    /// Asks IronCalc, on one frozen scratch copy, every question the walk
    /// has. Nothing is copied when no formula has a selector or a dynamic
    /// reference.
    ///
    /// Each round answers every site whose probes can be built; a site
    /// that needs a nested `INDIRECT` resolved first waits for the next.
    /// A nested site is always asked in the same round as, or before, the
    /// site that waits for it, so every round answers at least one site
    /// until none waits: the number of rounds is bounded by the deepest
    /// nesting plus one, never by a constant.
    fn probe(&mut self, formulas: &[(Key, Arc<Node>)]) {
        let mut scratch: Option<Scratch> = None;
        loop {
            self.mode = Mode::Plan;
            self.plan = Plan::default();
            for (key, node) in formulas {
                self.formula(node, *key, &mut Sink::default());
            }
            let plan = std::mem::take(&mut self.plan);
            if plan.pending.is_empty() && plan.arity.is_empty() {
                // Nothing left to ask; a site still waiting (not expected)
                // stays unanswered, which reads as unknown.
                break;
            }
            if scratch.is_none() {
                scratch = Scratch::new(self.model).ok();
            }
            let Some(scratch) = scratch.as_mut() else {
                for ask in plan.pending {
                    self.answers.insert(ask.site, None);
                    if matches!(ask.fun, Fun::Indirect | Fun::Offset) {
                        self.targets.insert(ask.site, Target::Unknown);
                    }
                }
                for (key, _) in plan.arity {
                    self.arity.insert(key, None);
                }
                break;
            };
            let calls: Vec<((String, usize), Option<usize>)> = plan
                .arity
                .into_iter()
                .map(|(key, call)| (key, scratch.add((0, 1, 1), call)))
                .collect();
            let mut asked = Vec::with_capacity(plan.pending.len());
            for ask in plan.pending {
                let ids: Vec<Vec<Option<usize>>> = ask
                    .sets
                    .into_iter()
                    .map(|set| {
                        set.into_iter()
                            .map(|p| scratch.add(ask.ctx.key(), p))
                            .collect()
                    })
                    .collect();
                asked.push((ask.site, ask.ctx, ask.fun, ask.variants, ids));
            }
            let values = scratch.evaluate();
            let value = |id: &Option<usize>| id.map_or(Pv::Other, |id| values[id].clone());
            for (key, id) in calls {
                let answer = match value(&id) {
                    Pv::Other => None,
                    v => Some(
                        matches!(&v, Pv::Err(Error::ERROR, m) if m == "Wrong number of arguments"),
                    ),
                };
                self.arity.insert(key, answer);
            }
            for (site, ctx, fun, variants, ids) in asked {
                let mut sets: Vec<Vec<Pv>> = ids
                    .iter()
                    .map(|set| set.iter().map(value).collect())
                    .collect();
                if variants {
                    self.targets.insert(site, self.candidates(ctx, fun, &sets));
                    self.answers.insert(site, None);
                    continue;
                }
                let answers = sets.pop().unwrap_or_default();
                if fun == Fun::Indirect {
                    let target = self.indirect_target(ctx, &answers);
                    self.targets.insert(site, target);
                }
                self.answers.insert(site, Some(answers));
            }
            if plan.deferred == 0 {
                break;
            }
        }
        self.mode = Mode::Exact;
    }

    /// The cycles of the graph that takes every argument of every selector:
    /// the only cells whose values an evaluation can see unfinished.
    fn static_cycles(&mut self, formulas: &[(Key, Arc<Node>)], spills: &[(Key, Key)]) {
        if self.answers.is_empty() {
            return;
        }
        self.mode = Mode::Superset;
        let mut vertices = Interner::default();
        for (key, node) in formulas {
            let mut sink = Sink::default();
            self.formula(node, *key, &mut sink);
            let v = vertices.intern(*key) as usize;
            let reads = sink
                .reads
                .iter()
                .chain(&sink.possible)
                .map(|k| vertices.intern(*k))
                .collect();
            vertices.reads[v] = reads;
        }
        for (child, anchor) in spills {
            let v = vertices.intern(*child) as usize;
            let w = vertices.intern(*anchor);
            vertices.reads[v] = vec![w];
        }
        let reads = &vertices.reads;
        for (i, component) in cycles(reads.len(), |v| &reads[v], |_| true)
            .into_iter()
            .enumerate()
        {
            for v in component {
                self.cycles.insert(vertices.keys[v], i as u32);
            }
        }
        self.mode = Mode::Exact;
    }
}

/// Strongly connected components of the vertices `inner` selects that have
/// more than one member or a self-edge (iterative Tarjan).
pub(crate) fn cycles<'a>(
    n: usize,
    successors: impl Fn(usize) -> &'a [u32],
    inner: impl Fn(usize) -> bool,
) -> Vec<Vec<usize>> {
    const UNSEEN: u32 = u32::MAX;
    let mut order = vec![UNSEEN; n];
    let mut low = vec![0u32; n];
    let mut on_stack = vec![false; n];
    let mut stack: Vec<usize> = Vec::new();
    let mut calls: Vec<(usize, usize)> = Vec::new();
    let mut counter = 0u32;
    let mut components = Vec::new();
    for root in 0..n {
        if !inner(root) || order[root] != UNSEEN {
            continue;
        }
        order[root] = counter;
        low[root] = counter;
        counter += 1;
        stack.push(root);
        on_stack[root] = true;
        calls.push((root, 0));
        while let Some(&mut (v, ref mut pos)) = calls.last_mut() {
            let next = successors(v);
            if *pos < next.len() {
                let w = next[*pos] as usize;
                *pos += 1;
                if !inner(w) {
                    continue;
                }
                if order[w] == UNSEEN {
                    order[w] = counter;
                    low[w] = counter;
                    counter += 1;
                    stack.push(w);
                    on_stack[w] = true;
                    calls.push((w, 0));
                } else if on_stack[w] {
                    low[v] = low[v].min(order[w]);
                }
                continue;
            }
            calls.pop();
            if let Some(&(u, _)) = calls.last() {
                low[u] = low[u].min(low[v]);
            }
            if low[v] == order[v] {
                let mut members = Vec::new();
                while let Some(w) = stack.pop() {
                    on_stack[w] = false;
                    members.push(w);
                    if w == v {
                        break;
                    }
                }
                if members.len() > 1 || successors(v).contains(&(v as u32)) {
                    components.push(members);
                }
            }
        }
    }
    components
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Role {
    /// A literal, a blank or an address with no stored cell.
    Leaf,
    Formula,
    /// An occupied, unauthored spill child.
    Spill,
}

/// The committed direct-read graph, with every proof node materialized.
pub(crate) struct Graph {
    index: FxMap<Key, u32>,
    /// One node per vertex, sorted by address.
    pub nodes: Vec<LineageNode>,
    offsets: Vec<u32>,
    edges: Vec<u32>,
    /// Reads that only an untrusted or unanswered selector would make.
    possible_offsets: Vec<u32>,
    possible_edges: Vec<u32>,
    /// Whether the vertex has possible reads or a read with no known target.
    pub approximate: Vec<bool>,
    /// Whether the vertex has a read with no enumerable set of destinations:
    /// it may read any cell.
    pub wild: Vec<bool>,
}

/// Assigns each address a dense vertex number on first sight.
#[derive(Default)]
struct Interner {
    slots: FxMap<Key, u32>,
    keys: Vec<Key>,
    roles: Vec<Role>,
    reads: Vec<Vec<u32>>,
    possible: Vec<Vec<u32>>,
    approximate: Vec<bool>,
    wild: Vec<bool>,
}

impl Interner {
    fn intern(&mut self, key: Key) -> u32 {
        let next = self.keys.len() as u32;
        let v = *self.slots.entry(key).or_insert(next);
        if v == next {
            self.keys.push(key);
            self.roles.push(Role::Leaf);
            self.reads.push(Vec::new());
            self.possible.push(Vec::new());
            self.approximate.push(false);
            self.wild.push(false);
        }
        v
    }
}

pub(crate) type Values = FxMap<Key, CellValue>;

pub(crate) struct Inputs<'a> {
    pub model: &'a Model<'static>,
    pub ids: &'a [u32],
    pub inputs: &'a BTreeMap<Key, Arc<str>>,
    pub values: &'a Values,
    pub last_tx: &'a FxMap<Key, u64>,
}

/// A closure over the graph: its vertices in address order, and the first
/// approximate vertex in it, if any.
pub(crate) struct Closure {
    pub vertices: Vec<u32>,
    pub approximate: Option<usize>,
}

impl Graph {
    pub(crate) fn build(src: Inputs) -> Graph {
        let Inputs {
            model,
            ids,
            inputs,
            values,
            last_tx,
        } = src;
        let addr = |k: Key| (ids[k.0 as usize], k.1, k.2);
        let mut formulas: Vec<(Key, Arc<Node>)> = Vec::new();
        let mut spills: Vec<(Key, Key)> = Vec::new();
        for (sheet, ws) in model.workbook.worksheets.iter().enumerate() {
            let sheet = sheet as u32;
            for (row, col, cell) in ws.sheet_data.cells() {
                match &*cell {
                    Cell::CellFormula { f, .. } | Cell::ArrayFormula { f, .. } => {
                        if let Some((node, _)) = model
                            .parsed_formulas
                            .get(sheet as usize)
                            .and_then(|p| p.get(*f as usize))
                        {
                            formulas.push(((sheet, row, col), node.clone()));
                        }
                    }
                    Cell::SpillCell { a, .. } => {
                        spills.push(((sheet, row, col), (sheet, a.0, a.1)))
                    }
                    _ => {}
                }
            }
        }
        let mut resolver = Resolver::new(model, values);
        resolver.note_subtotals(&formulas);
        resolver.probe(&formulas);
        resolver.static_cycles(&formulas, &spills);
        let mut vertices = Interner::default();
        let mut parsed = formulas.iter().peekable();
        for (sheet, ws) in model.workbook.worksheets.iter().enumerate() {
            let sheet = sheet as u32;
            for (row, col, cell) in ws.sheet_data.cells() {
                let key = (sheet, row, col);
                let mut sink = Sink::default();
                let role = match &*cell {
                    Cell::CellFormula { .. } | Cell::ArrayFormula { .. } => {
                        if let Some((_, node)) = parsed.next_if(|(k, _)| *k == key) {
                            resolver.formula(node, key, &mut sink);
                        }
                        Role::Formula
                    }
                    Cell::SpillCell { a, .. } => {
                        sink.reads.push((sheet, a.0, a.1));
                        Role::Spill
                    }
                    _ => Role::Leaf,
                };
                let v = vertices.intern(key) as usize;
                vertices.roles[v] = role;
                vertices.approximate[v] =
                    sink.approximate || sink.wild || !sink.possible.is_empty();
                vertices.wild[v] = sink.wild;
                if !sink.reads.is_empty() {
                    let reads: Vec<u32> = sink.reads.iter().map(|k| vertices.intern(*k)).collect();
                    vertices.reads[v] = reads;
                }
                if !sink.possible.is_empty() {
                    let possible: Vec<u32> =
                        sink.possible.iter().map(|k| vertices.intern(*k)).collect();
                    vertices.possible[v] = possible;
                }
            }
        }
        let Interner {
            mut slots,
            keys: unordered,
            roles: unordered_roles,
            reads: unordered_reads,
            possible: unordered_possible,
            approximate: unordered_approximate,
            wild: unordered_wild,
        } = vertices;
        let n = unordered.len();
        let mut order: Vec<u32> = (0..n as u32).collect();
        order.sort_unstable_by_key(|v| addr(unordered[*v as usize]));
        let mut rank = vec![0u32; n];
        for (r, v) in order.iter().enumerate() {
            rank[*v as usize] = r as u32;
        }
        for v in slots.values_mut() {
            *v = rank[*v as usize];
        }
        let keys: Vec<Key> = order.iter().map(|v| unordered[*v as usize]).collect();
        let roles: Vec<Role> = order.iter().map(|v| unordered_roles[*v as usize]).collect();
        let approximate: Vec<bool> = order
            .iter()
            .map(|v| unordered_approximate[*v as usize])
            .collect();
        let wild: Vec<bool> = order.iter().map(|v| unordered_wild[*v as usize]).collect();
        let mut offsets = Vec::with_capacity(n + 1);
        let mut edges: Vec<u32> = Vec::new();
        let mut possible_offsets = Vec::with_capacity(n + 1);
        let mut possible_edges: Vec<u32> = Vec::new();
        let mut nodes = Vec::with_capacity(n);
        offsets.push(0u32);
        possible_offsets.push(0u32);
        for (r, v) in order.iter().enumerate() {
            let from = edges.len();
            edges.extend(
                unordered_reads[*v as usize]
                    .iter()
                    .map(|w| rank[*w as usize]),
            );
            edges[from..].sort_unstable();
            let mut list = edges.split_off(from);
            list.dedup();
            let reads = Reads::from(
                list.iter()
                    .map(|w| addr(keys[*w as usize]))
                    .collect::<Vec<_>>(),
            );
            let mut maybe: Vec<u32> = unordered_possible[*v as usize]
                .iter()
                .map(|w| rank[*w as usize])
                .filter(|w| list.binary_search(w).is_err())
                .collect();
            maybe.sort_unstable();
            maybe.dedup();
            possible_edges.extend(maybe);
            possible_offsets.push(possible_edges.len() as u32);
            edges.extend(list);
            offsets.push(edges.len() as u32);
            let key = keys[r];
            let role = roles[r];
            nodes.push(LineageNode {
                cell: addr(key),
                value: values.get(&key).cloned().unwrap_or(CellValue::Blank),
                formula: match role {
                    Role::Formula => Some(match inputs.get(&key) {
                        Some(text) => text.clone(),
                        None => Arc::from(
                            model
                                .get_cell_formula(key.0, key.1, key.2)
                                .ok()
                                .flatten()
                                .unwrap_or_default()
                                .as_str(),
                        ),
                    }),
                    _ => None,
                },
                reads,
                last_tx: match role {
                    Role::Leaf => last_tx.get(&key).copied(),
                    _ => None,
                },
            });
        }
        Graph {
            index: slots,
            nodes,
            offsets,
            edges,
            possible_offsets,
            possible_edges,
            approximate,
            wild,
        }
    }

    pub(crate) fn vertex(&self, key: Key) -> Option<usize> {
        self.index.get(&key).map(|i| *i as usize)
    }

    pub(crate) fn successors(&self, v: usize) -> &[u32] {
        &self.edges[self.offsets[v] as usize..self.offsets[v + 1] as usize]
    }

    /// Reads of `v` that are possible but not confirmed.
    pub(crate) fn possible(&self, v: usize) -> &[u32] {
        &self.possible_edges
            [self.possible_offsets[v] as usize..self.possible_offsets[v + 1] as usize]
    }

    pub(crate) fn len(&self) -> usize {
        self.nodes.len()
    }

    /// The reflexive transitive closure of `start` over confirmed reads, and
    /// with `possible` over possible reads too, in address order.
    pub(crate) fn closure(&self, start: usize, possible: bool) -> Closure {
        let n = self.len();
        let mut seen = vec![0u64; n.div_ceil(64)];
        let mut stack = vec![start as u32];
        let mut found: Vec<u32> = Vec::new();
        let mut approximate = None;
        seen[start / 64] |= 1 << (start % 64);
        while let Some(v) = stack.pop() {
            found.push(v);
            if self.approximate[v as usize] && approximate.is_none() {
                approximate = Some(v as usize);
            }
            let more = if possible {
                self.possible(v as usize)
            } else {
                &[]
            };
            for &w in self.successors(v as usize).iter().chain(more) {
                let (word, bit) = (w as usize / 64, 1u64 << (w % 64));
                if seen[word] & bit == 0 {
                    seen[word] |= bit;
                    stack.push(w);
                }
            }
        }
        let vertices = if found.len() * 8 > seen.len() {
            let mut sorted = Vec::with_capacity(found.len());
            for (word, bits) in seen.iter().enumerate() {
                let mut bits = *bits;
                while bits != 0 {
                    sorted.push((word * 64 + bits.trailing_zeros() as usize) as u32);
                    bits &= bits - 1;
                }
            }
            sorted
        } else {
            found.sort_unstable();
            found
        };
        Closure {
            vertices,
            approximate,
        }
    }

    /// The exact proof of `target`, or the first node of its closure whose
    /// reads are only partly known.
    pub(crate) fn trace(&self, target: Addr, start: usize) -> Result<LineageProof, Addr> {
        let closure = self.closure(start, false);
        if let Some(v) = closure.approximate {
            return Err(self.nodes[v].cell);
        }
        Ok(LineageProof {
            target,
            nodes: closure
                .vertices
                .iter()
                .map(|v| self.nodes[*v as usize].clone())
                .collect(),
        })
    }
}

/// What one stored formula mentions, for the static integrity audit: every
/// rectangle its syntax names, on any branch, with the implicit extent of a
/// range that a criteria function reads in another range's shape ([`Walk`]),
/// and the statically known rectangles among the direct arguments of its
/// `SUM` calls.
#[derive(Default)]
pub(crate) struct Mentions {
    pub areas: Vec<Rect>,
    pub sums: Vec<Rect>,
    /// Whether the formula, or a name it expands, can read a cell its syntax
    /// does not name: it calls `INDIRECT` or `OFFSET`, spans a range between
    /// endpoints that are not both plain references, or has a criteria
    /// function reshape a range that is itself computed.
    pub dynamic: bool,
    /// Whether it does any of that inside the definition of a name it
    /// mentions, however it uses the name (a call, a bare mention, a
    /// callback handed to `MAP` or `REDUCE`, a `LET` binding, another name):
    /// what it reads has no known bound.
    pub unbounded: bool,
    /// Whether it, or a name it expands, calls a function whose value does
    /// not follow from the cells it mentions alone (volatile, or depending
    /// on the sheet, the clock or a formula's identity: [`Fun::Unfaithful`]).
    pub volatile: bool,
}

impl Mentions {
    /// Takes in what the definition of a mentioned name mentions.
    fn absorb(&mut self, definition: Mentions) {
        self.volatile |= definition.volatile;
        self.unbounded |= definition.dynamic || definition.unbounded;
        self.dynamic |= definition.dynamic;
        self.areas.extend(definition.areas);
        self.sums.extend(definition.sums);
    }
}

/// The static mentions of every stored formula, by address. No probe, value
/// or evaluation order is involved: only IronCalc's stored parse, its name
/// definitions and the sheet catalog.
pub(crate) fn static_mentions(model: &Model<'static>) -> Vec<(Key, Mentions)> {
    let values = Values::default();
    let mut resolver = Resolver::new(model, &values);
    let mut out = Vec::new();
    for (sheet, ws) in model.workbook.worksheets.iter().enumerate() {
        let sheet = sheet as u32;
        for (row, col, cell) in ws.sheet_data.cells() {
            let Some(f) = cell.get_formula() else {
                continue;
            };
            let Some((node, _)) = model
                .parsed_formulas
                .get(sheet as usize)
                .and_then(|p| p.get(f as usize))
            else {
                continue;
            };
            let ctx = Ctx { sheet, row, col };
            let mut mentions = Mentions::default();
            resolver.mention(node, ctx, &mut Vec::new(), &mut Vec::new(), &mut mentions);
            out.push(((sheet, row, col), mentions));
        }
    }
    out
}

/// The static mentions of the formulas stored at `keys` (`None` where no
/// formula is), as [`static_mentions`] finds them.
pub(crate) fn mentions_at(model: &Model<'static>, keys: &[Key]) -> Vec<(Key, Option<Mentions>)> {
    let values = Values::default();
    let mut resolver = Resolver::new(model, &values);
    keys.iter()
        .map(|&(sheet, row, col)| {
            let node = model
                .workbook
                .worksheets
                .get(sheet as usize)
                .and_then(|ws| ws.sheet_data.cell(row, col))
                .and_then(|cell| cell.get_formula())
                .and_then(|f| model.parsed_formulas.get(sheet as usize)?.get(f as usize));
            let mentions = node.map(|(node, _)| {
                let mut mentions = Mentions::default();
                resolver.mention(node, Ctx { sheet, row, col }, &mut Vec::new(), &mut Vec::new(), &mut mentions);
                mentions
            });
            ((sheet, row, col), mentions)
        })
        .collect()
}

/// Local names in scope (LET bindings and LAMBDA parameters, innermost
/// last) with their concrete reference-valued alternatives.
type Locals = Vec<(String, Vec<Rect>)>;

impl Resolver<'_> {
    /// Records what `node` mentions and returns its concrete
    /// reference-valued alternatives: what a `SUM` taking it as a direct
    /// argument statically sums. `expanding` holds the names on the current
    /// expansion path, which are cut when repeated.
    fn mention(
        &mut self,
        node: &Node,
        ctx: Ctx,
        locals: &mut Locals,
        expanding: &mut Vec<String>,
        out: &mut Mentions,
    ) -> Vec<Rect> {
        use Node::*;
        match node {
            ReferenceKind { .. } | RangeKind { .. } => {
                let rect = self.static_area(node, ctx);
                out.areas.extend(rect);
                rect.into_iter().collect()
            }
            OpRangeKind { left, right } => {
                let a = self.mention(left, ctx, locals, expanding, out);
                let b = self.mention(right, ctx, locals, expanding, out);
                let named = |n: &Node| {
                    matches!(
                        n,
                        ReferenceKind { .. } | RangeKind { .. } | DefinedNameKind { .. }
                    )
                };
                match (&a[..], &b[..]) {
                    ([a], [b]) if named(left) && named(right) && a.sheet == b.sheet => {
                        let span = Rect::new(a.sheet, a.r1, a.c1, b.r2, b.c2);
                        out.areas.extend(span);
                        span.into_iter().collect()
                    }
                    _ => {
                        out.dynamic = true;
                        Vec::new()
                    }
                }
            }
            OpIntersectKind { left, right } => {
                let a = self.operand_areas(left, ctx, locals, expanding, out);
                let b = self.operand_areas(right, ctx, locals, expanding, out);
                let overlap: Vec<Rect> = a
                    .iter()
                    .flat_map(|x| {
                        b.iter().filter_map(move |y| {
                            let (r1, c1) = (x.r1.max(y.r1), x.c1.max(y.c1));
                            let (r2, c2) = (x.r2.min(y.r2), x.c2.min(y.c2));
                            (x.sheet == y.sheet && r1 <= r2 && c1 <= c2)
                                .then(|| Rect::new(x.sheet, r1, c1, r2, c2))
                                .flatten()
                        })
                    })
                    .collect();
                out.areas.extend(overlap.iter().copied());
                overlap
            }
            OpUnionKind(parts) => parts
                .iter()
                .flat_map(|p| self.mention(p, ctx, locals, expanding, out))
                .collect(),
            DefinedNameKind {
                name,
                formula,
                scope,
                ..
            } => {
                // IronCalc parses a LET identifier that spells a workbook
                // name as that name: the binding still shadows it.
                if let Some((_, areas)) = locals
                    .iter()
                    .rev()
                    .find(|(n, _)| n.eq_ignore_ascii_case(name))
                {
                    return areas.clone();
                }
                let key = name.to_uppercase();
                if expanding.contains(&key) {
                    return Vec::new();
                }
                match self.name(formula, *scope) {
                    Some(NameDef::Area(rect)) => {
                        out.areas.extend(rect);
                        rect.into_iter().collect()
                    }
                    Some(NameDef::Expr(expr)) => {
                        expanding.push(key);
                        let mut body = Mentions::default();
                        let areas = self.mention(&expr, ctx, &mut Vec::new(), expanding, &mut body);
                        expanding.pop();
                        out.absorb(body);
                        areas
                    }
                    None => Vec::new(),
                }
            }
            NamedVariableKind { name, .. } => {
                match locals
                    .iter()
                    .rev()
                    .find(|(n, _)| n.eq_ignore_ascii_case(name))
                {
                    Some((_, areas)) => areas.clone(),
                    // Not bound here: a named function used as a value
                    // (`MAP(A1:A3, MyFn)`), whoever ends up calling it.
                    None => {
                        self.function_mentions(name, ctx, expanding, out);
                        Vec::new()
                    }
                }
            }
            FunctionKind { args, .. } => {
                let fun = self.functions.of(node);
                if fun == Fun::Let && args.len() % 2 == 1 {
                    let depth = locals.len();
                    for pair in args[..args.len() - 1].chunks(2) {
                        let areas = self.mention(&pair[1], ctx, locals, expanding, out);
                        if let NamedVariableKind { name, .. } | DefinedNameKind { name, .. } =
                            &pair[0]
                        {
                            locals.push((name.clone(), areas));
                        }
                    }
                    let result = self.mention(&args[args.len() - 1], ctx, locals, expanding, out);
                    locals.truncate(depth);
                    return result;
                }
                let alternatives: Vec<Vec<Rect>> = args
                    .iter()
                    .map(|a| self.mention(a, ctx, locals, expanding, out))
                    .collect();
                out.dynamic |= matches!(fun, Fun::Indirect | Fun::Offset);
                out.volatile |= fun == Fun::Unfaithful;
                // The implicit extent of each range a criteria function
                // reads in the shape of the one it walks.
                if let Fun::Criteria(walk) = fun {
                    if let Some((walked, followers)) = walk.reshaped(args.len()) {
                        for i in followers {
                            // A computed range is placed by the active graph.
                            out.dynamic |=
                                alternatives[walked].is_empty() || alternatives[i].is_empty();
                            for shape in &alternatives[walked] {
                                for onto in &alternatives[i] {
                                    out.areas.extend(reshape(*shape, *onto));
                                }
                            }
                        }
                    }
                }
                match fun {
                    Fun::Sum => {
                        out.sums.extend(alternatives.into_iter().flatten());
                        Vec::new()
                    }
                    Fun::If | Fun::Choose => alternatives.into_iter().skip(1).flatten().collect(),
                    _ => Vec::new(),
                }
            }
            LambdaDefKind { parameters, body } => {
                let depth = locals.len();
                // Parameters shadow outer names; their field is private to
                // the parser, so the name is read from its debug form.
                for p in parameters {
                    let debug = format!("{p:?}");
                    let name = debug
                        .split_once("name: \"")
                        .and_then(|(_, rest)| rest.split_once('"'))
                        .map(|(name, _)| name.to_string());
                    match name {
                        Some(name) => locals.push((name, Vec::new())),
                        // Unreadable: shadow every outer local.
                        None => locals.extend(
                            locals[..depth]
                                .iter()
                                .map(|(n, _)| (n.clone(), Vec::new()))
                                .collect::<Vec<_>>(),
                        ),
                    }
                }
                self.mention(body, ctx, locals, expanding, out);
                locals.truncate(depth);
                Vec::new()
            }
            LambdaCallKind { lambda, args } => {
                self.mention(lambda, ctx, locals, expanding, out);
                for arg in args {
                    self.mention(arg, ctx, locals, expanding, out);
                }
                Vec::new()
            }
            NamedFunctionKind { name, args, .. } => {
                for arg in args {
                    self.mention(arg, ctx, locals, expanding, out);
                }
                self.function_mentions(name, ctx, expanding, out);
                Vec::new()
            }
            UnaryKind { right, .. }
            | ImplicitIntersection { child: right, .. }
            | SpillRangeOperator { child: right } => {
                self.mention(right, ctx, locals, expanding, out);
                Vec::new()
            }
            OpSumKind { left, right, .. }
            | OpProductKind { left, right, .. }
            | OpPowerKind { left, right }
            | CompareKind { left, right, .. }
            | OpConcatenateKind { left, right } => {
                self.mention(left, ctx, locals, expanding, out);
                self.mention(right, ctx, locals, expanding, out);
                Vec::new()
            }
            _ => Vec::new(),
        }
    }

    /// Records what the body of the named function `name` mentions, if
    /// there is such a function: for a call of it and for any other use of
    /// its name.
    fn function_mentions(
        &mut self,
        name: &str,
        ctx: Ctx,
        expanding: &mut Vec<String>,
        out: &mut Mentions,
    ) {
        let key = name.to_uppercase();
        if expanding.contains(&key) {
            return;
        }
        let Some((formula, scope, parameters)) = self.named_function(name, ctx.sheet) else {
            return;
        };
        let mut params: Locals = parameters.into_iter().map(|p| (p, Vec::new())).collect();
        match self.name(&formula, scope) {
            Some(NameDef::Area(rect)) => out.areas.extend(rect),
            Some(NameDef::Expr(expr)) => {
                expanding.push(key);
                let mut body = Mentions::default();
                self.mention(&expr, ctx, &mut params, expanding, &mut body);
                expanding.pop();
                out.absorb(body);
            }
            None => {}
        }
    }

    /// The areas of an operand of the intersection operator. A plain
    /// reference contributes only to the overlap, not as a mention of its
    /// own; anything else is walked as usual.
    fn operand_areas(
        &mut self,
        node: &Node,
        ctx: Ctx,
        locals: &mut Locals,
        expanding: &mut Vec<String>,
        out: &mut Mentions,
    ) -> Vec<Rect> {
        match node {
            Node::ReferenceKind { .. } | Node::RangeKind { .. } => {
                self.static_area(node, ctx).into_iter().collect()
            }
            _ => {
                let mut inner = Mentions::default();
                let areas = self.mention(node, ctx, locals, expanding, &mut inner);
                out.sums.extend(inner.sums);
                out.dynamic |= inner.dynamic;
                out.unbounded |= inner.unbounded;
                out.volatile |= inner.volatile;
                out.areas
                    .extend(inner.areas.into_iter().filter(|a| !areas.contains(a)));
                areas
            }
        }
    }

    /// A reference or range bound at the formula's position.
    fn static_area(&mut self, node: &Node, ctx: Ctx) -> Option<Rect> {
        match self.area(node, ctx, &mut Sink::default(), false) {
            Ref::Area { rect, .. } => rect,
            _ => None,
        }
    }

    /// The body, scope and parameter names of the named function `name` as
    /// seen from `sheet`: a function local to that sheet first, then a
    /// workbook function (upstream `get_parsed_named_function`).
    fn named_function(&self, name: &str, sheet: u32) -> Option<(String, Option<u32>, Vec<String>)> {
        let workbook = &self.model.workbook;
        let id = workbook.worksheets.get(sheet as usize).map(|w| w.sheet_id);
        let matching = |local: bool| {
            workbook.named_functions.iter().find(|f| {
                f.name.eq_ignore_ascii_case(name)
                    && if local {
                        f.sheet_id.is_some() && f.sheet_id == id
                    } else {
                        f.sheet_id.is_none()
                    }
            })
        };
        let f = matching(true).or_else(|| matching(false))?;
        let scope = f.sheet_id.and(Some(sheet));
        let parameters = f.parameters.iter().map(|p| p.name.clone()).collect();
        Some((f.formula.clone(), scope, parameters))
    }
}
