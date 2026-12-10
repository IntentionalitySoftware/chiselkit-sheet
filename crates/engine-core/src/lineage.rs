//! Formula lineage, resolved outside IronCalc's evaluator.
//!
//! After every committed batch the stored parse of each formula (IronCalc's
//! own parser output, kept in `Model::parsed_formulas`) is walked once.
//! References are coordinates until a value consumes them; selectors
//! (`IF` predicates, `OFFSET` offsets, `INDIRECT` text) are read from the
//! committed values. The result is a direct-read graph over stable
//! addresses, from which `trace_cell` takes a closure and
//! `verify_integrity` takes SCCs, `SUM` boundaries and inbound reads.

use std::collections::{BTreeMap, HashMap};
use std::hash::{BuildHasherDefault, Hasher};
use std::sync::Arc;

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::parser::{new_parser_english, Node, Parser};
use engine_base::expressions::token::{OpCompare, OpProduct, OpSum, OpUnary, TokenType};
use engine_base::expressions::types::CellReferenceRC;
use engine_base::number_format::{number_to_text, to_excel_precision, to_precision};
use engine_base::types::Cell;
use engine_base::Model;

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

    fn push_members(&self, reads: &mut Vec<Key>) {
        reads.extend(self.members());
    }

    /// Every address, row by row.
    fn members(self) -> impl Iterator<Item = Key> {
        (self.r1..=self.r2).flat_map(move |r| (self.c1..=self.c2).map(move |c| (self.sheet, r, c)))
    }
}

#[derive(Clone, Copy)]
struct Ctx {
    sheet: u32,
    row: i32,
    col: i32,
}

/// A scalar selector value.
#[derive(Clone, Debug)]
enum Sv {
    Num(f64),
    Text(String),
    Bool(bool),
    Blank,
    Err(String),
    /// Not known without IronCalc's evaluator: arrays, multi-cell values,
    /// formatted text numbers and functions outside the interpreter.
    Unknown,
}

fn error(text: &str) -> Sv {
    Sv::Err(text.into())
}

impl Sv {
    fn of(value: Option<&CellValue>) -> Sv {
        match value {
            None | Some(CellValue::Blank) => Sv::Blank,
            Some(CellValue::Number(n)) => Sv::Num(*n),
            Some(CellValue::Text(s)) => Sv::Text(s.clone()),
            Some(CellValue::Boolean(b)) => Sv::Bool(*b),
            Some(CellValue::Error(e)) => Sv::Err(e.clone()),
        }
    }

    /// IronCalc's cast to a number. Text that does not read as a plain
    /// number may still be a formatted one (a date, a currency), which only
    /// the evaluator can tell.
    fn number(self) -> Result<f64, Sv> {
        match self {
            Sv::Num(n) => Ok(n),
            Sv::Bool(b) => Ok(if b { 1.0 } else { 0.0 }),
            Sv::Blank => Ok(0.0),
            Sv::Text(s) => s
                .trim()
                .parse::<f64>()
                .ok()
                .filter(|n| n.is_finite())
                .ok_or(Sv::Unknown),
            other => Err(other),
        }
    }

    fn truth(self) -> Result<bool, Sv> {
        match self {
            Sv::Num(n) => Ok(n != 0.0),
            Sv::Bool(b) => Ok(b),
            Sv::Blank => Ok(false),
            Sv::Text(s) => match s.to_lowercase().as_str() {
                "true" => Ok(true),
                "false" => Ok(false),
                _ => Err(error("#VALUE!")),
            },
            other => Err(other),
        }
    }

    fn text(self) -> Result<String, Sv> {
        match self {
            Sv::Num(n) => Ok(number_to_text(n)),
            Sv::Text(s) => Ok(s),
            Sv::Bool(b) => Ok(if b { "TRUE" } else { "FALSE" }.into()),
            Sv::Blank => Ok(String::new()),
            other => Err(other),
        }
    }

    /// Neither an error nor unknown: what an eager operator may combine.
    fn settled(&self) -> bool {
        !matches!(self, Sv::Err(_) | Sv::Unknown)
    }
}

/// IronCalc's `^`: `0^0` is `#NUM!`, odd roots of negative numbers are real,
/// overflow is `#NUM!` and a vanishing base to a negative power `#DIV/0!`.
fn power(x: f64, y: f64) -> Sv {
    if x == 0.0 && y == 0.0 {
        return error("#NUM!");
    }
    if y == 0.0 {
        return Sv::Num(1.0);
    }
    let result = if x < 0.0 && one_over_odd_integer(y) {
        -(-x).powf(y)
    } else {
        x.powf(y)
    };
    if result.is_infinite() {
        return error(if y < 0.0 { "#DIV/0!" } else { "#NUM!" });
    }
    if result.is_nan() {
        return error("#NUM!");
    }
    Sv::Num(result)
}

fn one_over_odd_integer(y: f64) -> bool {
    const TOLERANCE: f64 = 1.0 / (16_777_216.0 * 16_777_216.0);
    let inverse = 1.0 / y;
    let integer = inverse.round();
    (inverse - integer).abs() <= integer.abs() * TOLERANCE && integer % 2.0 != 0.0
}

/// IronCalc's ROUND after its 15-digit precision step.
fn round(value: f64, digits: f64) -> Sv {
    let value = to_precision(value, 15);
    let digits = if digits > 0.0 {
        digits.floor()
    } else {
        digits.ceil()
    };
    let scale = 10f64.powf(digits);
    if scale == 0.0 {
        return Sv::Num(0.0);
    }
    let scaled = value * scale;
    if !scaled.is_finite() {
        return Sv::Num(value);
    }
    let result = to_precision(scaled, 15).round() / scale;
    if result.is_finite() {
        Sv::Num(result)
    } else {
        error("#NUM!")
    }
}

/// IronCalc's ordering for comparison operators: numbers, then text
/// (case-insensitive), then booleans; a blank is 0, "" or FALSE.
fn compare(left: &Sv, right: &Sv) -> std::cmp::Ordering {
    use std::cmp::Ordering::*;
    let rank = |v: &Sv| match v {
        Sv::Num(_) => 0,
        Sv::Text(_) => 1,
        _ => 2,
    };
    let fill = |v: &Sv, other: &Sv| match (v, other) {
        (Sv::Blank, Sv::Text(_)) => Sv::Text(String::new()),
        (Sv::Blank, Sv::Bool(_)) => Sv::Bool(false),
        (Sv::Blank, _) => Sv::Num(0.0),
        (v, _) => v.clone(),
    };
    let (l, r) = (fill(left, right), fill(right, left));
    match (&l, &r) {
        (Sv::Num(a), Sv::Num(b)) => {
            let (a, b) = (to_excel_precision(*a, 15), to_excel_precision(*b, 15));
            if (b - a).abs() < f64::EPSILON {
                Equal
            } else if a < b {
                Less
            } else {
                Greater
            }
        }
        (Sv::Text(a), Sv::Text(b)) => a.to_uppercase().cmp(&b.to_uppercase()),
        (Sv::Bool(a), Sv::Bool(b)) => a.cmp(b),
        _ => rank(&l).cmp(&rank(&r)),
    }
}

/// An eager arithmetic operator: the left operand's error comes first.
fn arithmetic(a: Sv, b: Sv, op: impl Fn(f64, f64) -> Sv) -> Sv {
    match (a.number(), b.number()) {
        (Ok(a), Ok(b)) => op(a, b),
        (Err(e), _) | (_, Err(e)) => e,
    }
}

enum Ref {
    /// Not a reference-valued expression.
    No,
    /// A reference, resolved to a rectangle or to nothing (#REF!).
    Area(Option<Rect>),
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
    Min,
    Max,
    Average,
    Abs,
    Round,
    And,
    Or,
    Not,
    Indirect,
    Offset,
    /// Takes references for their coordinates only.
    Coordinates,
    Other,
}

/// Functions are identified by comparing with exemplars parsed by
/// IronCalc's parser, since its function enum is not exported.
struct Functions(Vec<(Node, Fun)>);

impl Functions {
    fn new(parser: &mut Parser) -> Self {
        let context = CellReferenceRC {
            sheet: "Sheet1".into(),
            row: 1,
            column: 1,
        };
        let exemplars = [
            ("IF(1,1)", Fun::If),
            ("CHOOSE(1,1)", Fun::Choose),
            ("IFERROR(1,1)", Fun::IfError),
            ("IFNA(1,1)", Fun::IfNa),
            ("SWITCH(1,1,1)", Fun::Switch),
            ("IFS(1,1)", Fun::Ifs),
            ("SUM(1)", Fun::Sum),
            ("MIN(1)", Fun::Min),
            ("MAX(1)", Fun::Max),
            ("AVERAGE(1)", Fun::Average),
            ("ABS(1)", Fun::Abs),
            ("ROUND(1,1)", Fun::Round),
            ("AND(1)", Fun::And),
            ("OR(1)", Fun::Or),
            ("NOT(1)", Fun::Not),
            ("INDIRECT(1)", Fun::Indirect),
            ("OFFSET(A1,1,1)", Fun::Offset),
            ("ROW(A1)", Fun::Coordinates),
            ("COLUMN(A1)", Fun::Coordinates),
            ("ROWS(A1)", Fun::Coordinates),
            ("COLUMNS(A1)", Fun::Coordinates),
            ("ISREF(A1)", Fun::Coordinates),
        ];
        Functions(
            exemplars
                .iter()
                .map(|(text, fun)| (parser.parse(text, &context), *fun))
                .filter(|(node, _)| matches!(node, Node::FunctionKind { .. }))
                .collect(),
        )
    }

    fn of(&self, node: &Node) -> Fun {
        self.0
            .iter()
            .find(|(exemplar, _)| same_function(node, exemplar))
            .map_or(Fun::Other, |(_, fun)| *fun)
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

/// Resolves the direct reads of formulas against committed values.
pub(crate) struct Resolver<'m> {
    model: &'m Model<'static>,
    values: &'m Values,
    parser: Parser<'static>,
    functions: Functions,
    names: HashMap<(String, Option<u32>), NameDef>,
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

    /// A1 text naming one cell or one range, as IronCalc's INDIRECT and
    /// defined names read it: a single reference token.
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

    /// The direct reads of a stored formula at `key` and the rectangles
    /// that are direct reference arguments of an active `SUM`.
    pub(crate) fn formula(
        &mut self,
        node: &Node,
        key: Key,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) {
        let ctx = Ctx {
            sheet: key.0,
            row: key.1,
            col: key.2,
        };
        self.eval(node, ctx, reads, sums, false);
    }

    fn value(&self, key: Key) -> Sv {
        Sv::of(self.values.get(&key))
    }

    fn area(&mut self, node: &Node, ctx: Ctx, reads: &mut Vec<Key>, sums: &mut Vec<Rect>) -> Ref {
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
                Ref::Area(Rect::new(*sheet_index, r, c, r, c))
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
                let ra = if *absolute_row1 {
                    *row1
                } else {
                    row1 + ctx.row
                };
                let ca = if *absolute_column1 {
                    *column1
                } else {
                    column1 + ctx.col
                };
                let rb = if *absolute_row2 {
                    *row2
                } else {
                    row2 + ctx.row
                };
                let cb = if *absolute_column2 {
                    *column2
                } else {
                    column2 + ctx.col
                };
                Ref::Area(Rect::new(*sheet_index, ra, ca, rb, cb))
            }
            Node::WrongReferenceKind { .. } | Node::WrongRangeKind { .. } => Ref::Area(None),
            Node::OpRangeKind { left, right } => {
                let a = self.endpoint(left, ctx, reads, sums);
                let b = self.endpoint(right, ctx, reads, sums);
                Ref::Area(match (a, b) {
                    (Some(a), Some(b)) if a.sheet == b.sheet => {
                        Rect::new(a.sheet, a.r1, a.c1, b.r2, b.c2)
                    }
                    _ => None,
                })
            }
            Node::OpIntersectKind { left, right } => {
                let a = self.endpoint(left, ctx, reads, sums);
                let b = self.endpoint(right, ctx, reads, sums);
                Ref::Area(match (a, b) {
                    (Some(a), Some(b)) if a.sheet == b.sheet => {
                        let (r1, c1) = (a.r1.max(b.r1), a.c1.max(b.c1));
                        let (r2, c2) = (a.r2.min(b.r2), a.c2.min(b.c2));
                        if r1 <= r2 && c1 <= c2 {
                            Rect::new(a.sheet, r1, c1, r2, c2)
                        } else {
                            None
                        }
                    }
                    _ => None,
                })
            }
            Node::DefinedNameKind { formula, scope, .. } => match self.name(formula, *scope) {
                Some(NameDef::Area(area)) => Ref::Area(area),
                Some(NameDef::Expr(expr)) => self.area(&expr, ctx, reads, sums),
                None => Ref::Area(None),
            },
            Node::ImplicitIntersection { child, .. } => match self.area(child, ctx, reads, sums) {
                Ref::Area(Some(r)) => Ref::Area(intersect(r, ctx)),
                other => other,
            },
            Node::SpillRangeOperator { child } => match self.area(child, ctx, reads, sums) {
                Ref::Area(Some(r)) if r.single() => Ref::Area(self.spill_range(r)),
                Ref::Area(_) => Ref::Area(None),
                Ref::No => Ref::No,
            },
            Node::FunctionKind { args, .. } => match self.functions.of(node) {
                Fun::Indirect => Ref::Area(self.indirect(args, ctx, reads, sums)),
                Fun::Offset => Ref::Area(self.offset(args, ctx, reads, sums)),
                Fun::Choose => self.choose_area(args, ctx, reads, sums),
                _ => Ref::No,
            },
            _ => Ref::No,
        }
    }

    /// CHOOSE returns its selected argument as a reference when that argument
    /// is one. Otherwise it is a value, see [`Resolver::eval`].
    fn choose_area(
        &mut self,
        args: &[Node],
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> Ref {
        if args.len() < 2 {
            return Ref::No;
        }
        let (mut r, mut s) = (Vec::new(), Vec::new());
        let Ok(n) = self.eval(&args[0], ctx, &mut r, &mut s, false).number() else {
            return Ref::No;
        };
        let i = n as usize;
        if i < 1 || i >= args.len() {
            return Ref::No;
        }
        match self.area(&args[i], ctx, &mut r, &mut s) {
            Ref::Area(area) => {
                reads.append(&mut r);
                sums.append(&mut s);
                Ref::Area(area)
            }
            Ref::No => Ref::No,
        }
    }

    /// One end of a range or intersection operator. An expression that is
    /// not a reference still contributes its reads.
    fn endpoint(
        &mut self,
        node: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> Option<Rect> {
        match self.area(node, ctx, reads, sums) {
            Ref::Area(area) => area,
            Ref::No => {
                self.eval(node, ctx, reads, sums, false);
                None
            }
        }
    }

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
            _ => None,
        }
    }

    fn indirect(
        &mut self,
        args: &[Node],
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> Option<Rect> {
        if args.is_empty() || args.len() > 2 {
            return None;
        }
        let text = self.eval(&args[0], ctx, reads, sums, false).text().ok()?;
        if args.len() == 2 && !self.eval(&args[1], ctx, reads, sums, false).truth().ok()? {
            return None;
        }
        self.reference_text(&text, Some(ctx.sheet)).flatten()
    }

    /// `OFFSET` the way IronCalc computes it. The base supplies coordinates
    /// only; offsets and dimensions are read until the first error.
    fn offset(
        &mut self,
        args: &[Node],
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> Option<Rect> {
        if !(3..=5).contains(&args.len()) {
            return None;
        }
        let base = match self.area(&args[0], ctx, reads, sums) {
            Ref::Area(area) => area?,
            Ref::No => {
                self.eval(&args[0], ctx, reads, sums, false);
                return None;
            }
        };
        let mut dims = Vec::with_capacity(4);
        for arg in &args[1..] {
            dims.push(self.eval(arg, ctx, reads, sums, false).number().ok()?);
        }
        let shift = |n: f64| n.trunc() as i32;
        let extent = |n: f64| {
            if n < 1.0 {
                n.ceil() as i32 - 1
            } else {
                n.floor() as i32 - 1
            }
        };
        let row = base.r1 + shift(dims[0]);
        let col = base.c1 + shift(dims[1]);
        let height = dims.get(2).map_or(base.r2 - base.r1, |n| extent(*n));
        let width = dims.get(3).map_or(base.c2 - base.c1, |n| extent(*n));
        if height < 0 || width < 0 {
            return None;
        }
        Rect::new(base.sheet, row, col, row + height, col + width)
    }

    /// Consumes `node` as a value: adds the cells it reads to `reads`, the
    /// rectangles of active `SUM` arguments to `sums`, and returns the value
    /// IronCalc gives it on the committed state when that is known.
    /// Selectors (IF, CHOOSE, IFERROR, IFNA, SWITCH, IFS) take only the
    /// arguments IronCalc evaluates; an unknown selector takes all of them.
    fn eval(
        &mut self,
        node: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
        sum_arg: bool,
    ) -> Sv {
        match self.area(node, ctx, reads, sums) {
            Ref::Area(None) => return error("#REF!"),
            Ref::Area(Some(r)) => {
                r.push_members(reads);
                if sum_arg {
                    sums.push(r);
                }
                return if r.single() {
                    self.value((r.sheet, r.r1, r.c1))
                } else {
                    Sv::Unknown
                };
            }
            Ref::No => {}
        }
        match node {
            Node::NumberKind(n) => Sv::Num(*n),
            Node::StringKind(s) => Sv::Text(s.replace("\"\"", "\"")),
            Node::BooleanKind(b) => Sv::Bool(*b),
            Node::ErrorKind(e) => Sv::Err(e.to_string()),
            Node::ParseErrorKind { .. } => error("#ERROR!"),
            Node::EmptyArgKind => Sv::Blank,
            Node::UnaryKind { kind, right } => {
                match self.eval(right, ctx, reads, sums, false).number() {
                    Ok(n) => Sv::Num(match kind {
                        OpUnary::Minus => -n,
                        OpUnary::Percentage => n / 100.0,
                    }),
                    Err(e) => e,
                }
            }
            Node::OpSumKind { kind, left, right } => {
                let (a, b) = self.operands(left, right, ctx, reads, sums);
                arithmetic(a, b, |a, b| {
                    Sv::Num(match kind {
                        OpSum::Add => a + b,
                        OpSum::Minus => a - b,
                    })
                })
            }
            Node::OpProductKind { kind, left, right } => {
                let (a, b) = self.operands(left, right, ctx, reads, sums);
                arithmetic(a, b, |a, b| match kind {
                    OpProduct::Times => Sv::Num(a * b),
                    OpProduct::Divide if b == 0.0 => error("#DIV/0!"),
                    OpProduct::Divide => Sv::Num(a / b),
                })
            }
            Node::OpPowerKind { left, right } => {
                let (a, b) = self.operands(left, right, ctx, reads, sums);
                arithmetic(a, b, power)
            }
            Node::CompareKind { kind, left, right } => {
                let (a, b) = self.operands(left, right, ctx, reads, sums);
                match (&a, &b) {
                    (Sv::Err(_) | Sv::Unknown, _) => a,
                    (_, Sv::Err(_) | Sv::Unknown) => b,
                    _ => {
                        let o = compare(&a, &b);
                        Sv::Bool(match kind {
                            OpCompare::Equal => o.is_eq(),
                            OpCompare::NonEqual => o.is_ne(),
                            OpCompare::LessThan => o.is_lt(),
                            OpCompare::GreaterThan => o.is_gt(),
                            OpCompare::LessOrEqualThan => o.is_le(),
                            OpCompare::GreaterOrEqualThan => o.is_ge(),
                        })
                    }
                }
            }
            Node::OpConcatenateKind { left, right } => {
                let (a, b) = self.operands(left, right, ctx, reads, sums);
                match (a.text(), b.text()) {
                    (Ok(a), Ok(b)) => Sv::Text(a + &b),
                    (Err(e), _) | (_, Err(e)) => e,
                }
            }
            Node::DefinedNameKind { formula, scope, .. } => match self.name(formula, *scope) {
                Some(NameDef::Expr(expr)) => self.eval(&expr, ctx, reads, sums, sum_arg),
                _ => error("#NAME?"),
            },
            Node::FunctionKind { args, .. } => self.function(node, args, ctx, reads, sums),
            Node::OpUnionKind(parts) => {
                for part in parts {
                    self.eval(part, ctx, reads, sums, sum_arg);
                }
                Sv::Unknown
            }
            Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
                self.eval(child, ctx, reads, sums, false);
                Sv::Unknown
            }
            Node::LambdaDefKind { body, .. } => {
                self.eval(body, ctx, reads, sums, false);
                Sv::Unknown
            }
            Node::LambdaCallKind { lambda, args } => {
                self.eval(lambda, ctx, reads, sums, false);
                self.all(args, ctx, reads, sums);
                Sv::Unknown
            }
            Node::NamedFunctionKind { args, .. } => {
                self.all(args, ctx, reads, sums);
                Sv::Unknown
            }
            _ => Sv::Unknown,
        }
    }

    /// Both operands of an eager binary operator, left first.
    fn operands(
        &mut self,
        left: &Node,
        right: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> (Sv, Sv) {
        let a = self.eval(left, ctx, reads, sums, false);
        let b = self.eval(right, ctx, reads, sums, false);
        (a, b)
    }

    /// Consumes every node in `args`; the value is unknown.
    fn all(&mut self, args: &[Node], ctx: Ctx, reads: &mut Vec<Key>, sums: &mut Vec<Rect>) -> Sv {
        for arg in args {
            self.eval(arg, ctx, reads, sums, false);
        }
        Sv::Unknown
    }

    fn function(
        &mut self,
        node: &Node,
        args: &[Node],
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> Sv {
        let arity = error("#ERROR!");
        match self.functions.of(node) {
            Fun::If => {
                if args.len() != 2 && args.len() != 3 {
                    return arity;
                }
                match self.eval(&args[0], ctx, reads, sums, false) {
                    Sv::Unknown => self.all(&args[1..], ctx, reads, sums),
                    p => match p.truth() {
                        Ok(true) => self.eval(&args[1], ctx, reads, sums, false),
                        Ok(false) => match args.get(2) {
                            Some(arm) => self.eval(arm, ctx, reads, sums, false),
                            None => Sv::Bool(false),
                        },
                        Err(e) => e,
                    },
                }
            }
            Fun::Choose => {
                if args.len() < 2 {
                    return arity;
                }
                match self.eval(&args[0], ctx, reads, sums, false).number() {
                    Ok(n) => {
                        let i = n as usize;
                        if i < 1 || i >= args.len() {
                            error("#VALUE!")
                        } else {
                            self.eval(&args[i], ctx, reads, sums, false)
                        }
                    }
                    Err(Sv::Unknown) => self.all(&args[1..], ctx, reads, sums),
                    Err(e) => e,
                }
            }
            fun @ (Fun::IfError | Fun::IfNa) => {
                if args.len() != 2 {
                    return arity;
                }
                match self.eval(&args[0], ctx, reads, sums, false) {
                    Sv::Err(e) if fun == Fun::IfError || e == "#N/A" => {
                        self.eval(&args[1], ctx, reads, sums, false)
                    }
                    Sv::Unknown => self.all(&args[1..], ctx, reads, sums),
                    v => v,
                }
            }
            Fun::Switch => {
                if args.len() < 3 {
                    return arity;
                }
                let subject = self.eval(&args[0], ctx, reads, sums, false);
                if !subject.settled() {
                    return match subject {
                        Sv::Unknown => self.all(&args[1..], ctx, reads, sums),
                        e => e,
                    };
                }
                let cases = (args.len() - 1) / 2;
                for i in 0..cases {
                    let case = self.eval(&args[2 * i + 1], ctx, reads, sums, false);
                    match case {
                        Sv::Unknown => return self.all(&args[2 * i + 2..], ctx, reads, sums),
                        Sv::Err(_) => return case,
                        _ if compare(&subject, &case).is_eq() => {
                            return self.eval(&args[2 * i + 2], ctx, reads, sums, false)
                        }
                        _ => {}
                    }
                }
                if args.len().is_multiple_of(2) {
                    self.eval(&args[args.len() - 1], ctx, reads, sums, false)
                } else {
                    error("#N/A")
                }
            }
            Fun::Ifs => {
                if args.len() < 2 || !args.len().is_multiple_of(2) {
                    return arity;
                }
                for i in 0..args.len() / 2 {
                    match self.eval(&args[2 * i], ctx, reads, sums, false) {
                        Sv::Unknown => return self.all(&args[2 * i + 1..], ctx, reads, sums),
                        c => match c.truth() {
                            Ok(true) => {
                                return self.eval(&args[2 * i + 1], ctx, reads, sums, false)
                            }
                            Ok(false) => {}
                            Err(e) => return e,
                        },
                    }
                }
                error("#N/A")
            }
            Fun::Sum => {
                if args.is_empty() {
                    return arity;
                }
                let mut total = Sv::Num(0.0);
                for arg in args {
                    let part = self.sum_argument(arg, ctx, reads, sums);
                    total = match (total, part) {
                        (Sv::Num(t), Sv::Num(p)) => Sv::Num(t + p),
                        (Sv::Num(_), other) => other,
                        (settled, _) => settled,
                    };
                }
                total
            }
            fun @ (Fun::Min | Fun::Max) => {
                if args.is_empty() {
                    return arity;
                }
                let pick = if fun == Fun::Min { f64::min } else { f64::max };
                let mut result = Ok(f64::NAN);
                for arg in args {
                    let part = self.extremum_argument(arg, ctx, reads, sums, pick);
                    result = match (result, part) {
                        (Ok(acc), Ok(None)) => Ok(acc),
                        (Ok(acc), Ok(Some(v))) => Ok(pick(v, acc)),
                        (Ok(_), Err(e)) => Err(e),
                        (Err(e), _) => Err(e),
                    };
                }
                match result {
                    Ok(n) if n.is_finite() => Sv::Num(n),
                    Ok(_) => Sv::Num(0.0),
                    Err(e) => e,
                }
            }
            Fun::Average => {
                if args.is_empty() {
                    return arity;
                }
                let (mut sum, mut count, mut result) = (0.0, 0.0, None);
                for arg in args {
                    let mut add = |v: Sv, result: &mut Option<Sv>| match v {
                        Sv::Num(n) => {
                            sum += n;
                            count += 1.0;
                        }
                        Sv::Blank => {}
                        Sv::Err(_) => *result = Some(v),
                        _ => *result = Some(Sv::Unknown),
                    };
                    match self.area(arg, ctx, reads, sums) {
                        Ref::Area(None) => {
                            if result.is_none() {
                                result = Some(error("#REF!"));
                            }
                        }
                        Ref::Area(Some(r)) => {
                            r.push_members(reads);
                            for key in r.members() {
                                if result.is_none() {
                                    add(self.value(key), &mut result);
                                }
                            }
                        }
                        Ref::No => {
                            let v = self.eval(arg, ctx, reads, sums, false);
                            if result.is_none() {
                                add(
                                    if matches!(v, Sv::Blank) {
                                        Sv::Unknown
                                    } else {
                                        v
                                    },
                                    &mut result,
                                );
                            }
                        }
                    }
                }
                match result {
                    Some(v) => v,
                    None if count == 0.0 => error("#DIV/0!"),
                    None => Sv::Num(sum / count),
                }
            }
            Fun::Abs => {
                if args.len() != 1 {
                    return arity;
                }
                match self.eval(&args[0], ctx, reads, sums, false).number() {
                    Ok(n) => Sv::Num(n.abs()),
                    Err(e) => e,
                }
            }
            Fun::Round => {
                if args.len() != 2 {
                    return arity;
                }
                let (a, b) = self.operands(&args[0], &args[1], ctx, reads, sums);
                match a.number() {
                    Ok(value) => match b.number() {
                        Ok(digits) => round(value, digits),
                        Err(e) => e,
                    },
                    Err(e) => e,
                }
            }
            fun @ (Fun::And | Fun::Or) => {
                if args.is_empty() {
                    return arity;
                }
                let fold = |acc: Option<bool>, v: bool| {
                    if fun == Fun::And {
                        acc.unwrap_or(true) && v
                    } else {
                        acc.unwrap_or(false) || v
                    }
                };
                let mut acc: Option<bool> = None;
                let mut result: Option<Sv> = None;
                for arg in args {
                    if matches!(arg, Node::EmptyArgKind) {
                        acc = Some(acc.unwrap_or(false));
                        continue;
                    }
                    let mut values = Vec::new();
                    match self.area(arg, ctx, reads, sums) {
                        Ref::Area(None) => values.push(error("#REF!")),
                        Ref::Area(Some(r)) => {
                            r.push_members(reads);
                            values.extend(r.members().map(|key| match self.value(key) {
                                Sv::Text(_) => Sv::Blank,
                                v => v,
                            }));
                        }
                        Ref::No => values.push(match self.eval(arg, ctx, reads, sums, false) {
                            Sv::Text(s) => match s.to_lowercase().as_str() {
                                "true" => Sv::Bool(true),
                                "false" => Sv::Bool(false),
                                _ => Sv::Blank,
                            },
                            v => v,
                        }),
                    }
                    for v in values {
                        if result.is_some() {
                            break;
                        }
                        match v {
                            Sv::Bool(b) => acc = Some(fold(acc, b)),
                            Sv::Num(n) => acc = Some(fold(acc, n != 0.0)),
                            Sv::Blank => {}
                            other => result = Some(other),
                        }
                    }
                }
                match (result, acc) {
                    (Some(v), _) => v,
                    (None, Some(b)) => Sv::Bool(b),
                    (None, None) => error("#VALUE!"),
                }
            }
            Fun::Not => {
                if args.len() != 1 {
                    return arity;
                }
                match self.eval(&args[0], ctx, reads, sums, false).truth() {
                    Ok(b) => Sv::Bool(!b),
                    Err(e) => e,
                }
            }
            Fun::Coordinates => {
                for arg in args {
                    if let Ref::No = self.area(arg, ctx, reads, sums) {
                        self.eval(arg, ctx, reads, sums, false);
                    }
                }
                Sv::Unknown
            }
            Fun::Indirect | Fun::Offset | Fun::Other => self.all(args, ctx, reads, sums),
        }
    }

    /// One argument of `SUM`: a reference contributes the numbers in its
    /// rectangle (and the rectangle itself to `sums`), anything else is cast
    /// to a number. The first error wins.
    fn sum_argument(
        &mut self,
        arg: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
    ) -> Sv {
        match self.area(arg, ctx, reads, sums) {
            Ref::Area(None) => error("#REF!"),
            Ref::Area(Some(r)) => {
                r.push_members(reads);
                sums.push(r);
                let mut part = 0.0;
                for key in r.members() {
                    match self.value(key) {
                        Sv::Num(n) => part += n,
                        e @ Sv::Err(_) => return e,
                        _ => {}
                    }
                }
                Sv::Num(part)
            }
            Ref::No => match arg {
                Node::OpUnionKind(parts) => {
                    let mut total = Sv::Num(0.0);
                    for part in parts {
                        let value = self.sum_argument(part, ctx, reads, sums);
                        total = match (total, value) {
                            (Sv::Num(t), Sv::Num(p)) => Sv::Num(t + p),
                            (Sv::Num(_), other) => other,
                            (settled, _) => settled,
                        };
                    }
                    total
                }
                _ => match self.eval(arg, ctx, reads, sums, false).number() {
                    Ok(n) => Sv::Num(n),
                    Err(e) => e,
                },
            },
        }
    }

    /// One argument of MIN or MAX: `Ok(None)` when it holds no number.
    fn extremum_argument(
        &mut self,
        arg: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
        pick: fn(f64, f64) -> f64,
    ) -> Result<Option<f64>, Sv> {
        match self.area(arg, ctx, reads, sums) {
            Ref::Area(None) => Err(error("#REF!")),
            Ref::Area(Some(r)) => {
                r.push_members(reads);
                let mut best: Option<f64> = None;
                for key in r.members() {
                    match self.value(key) {
                        Sv::Num(n) => best = Some(pick(n, best.unwrap_or(f64::NAN))),
                        e @ Sv::Err(_) => return Err(e),
                        _ => {}
                    }
                }
                Ok(best)
            }
            Ref::No => match self.eval(arg, ctx, reads, sums, false) {
                Sv::Blank if matches!(arg, Node::EmptyArgKind) => Ok(Some(0.0)),
                Sv::Blank => Err(Sv::Unknown),
                v => v.number().map(Some),
            },
        }
    }
}

/// Implicit intersection of a range with the formula's row or column.
fn intersect(r: Rect, ctx: Ctx) -> Option<Rect> {
    if r.single() {
        Some(r)
    } else if r.c1 == r.c2 && (r.r1..=r.r2).contains(&ctx.row) {
        Rect::new(r.sheet, ctx.row, r.c1, ctx.row, r.c1)
    } else if r.r1 == r.r2 && (r.c1..=r.c2).contains(&ctx.col) {
        Rect::new(r.sheet, r.r1, ctx.col, r.r1, ctx.col)
    } else {
        None
    }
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
    pub keys: Vec<Key>,
    pub roles: Vec<Role>,
    offsets: Vec<u32>,
    edges: Vec<u32>,
    /// Whether any vertex reads this one.
    pub inbound: Vec<bool>,
    /// Distinct direct reference arguments of active `SUM`s.
    pub sums: Vec<Rect>,
}

/// Assigns each address a dense vertex number on first sight.
#[derive(Default)]
struct Interner {
    slots: FxMap<Key, u32>,
    keys: Vec<Key>,
    roles: Vec<Role>,
    reads: Vec<Vec<u32>>,
}

impl Interner {
    fn intern(&mut self, key: Key) -> u32 {
        let next = self.keys.len() as u32;
        let v = *self.slots.entry(key).or_insert(next);
        if v == next {
            self.keys.push(key);
            self.roles.push(Role::Leaf);
            self.reads.push(Vec::new());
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
        let mut resolver = Resolver::new(model, values);
        let mut vertices = Interner::default();
        let mut sums = Vec::new();
        let mut scratch = Vec::new();
        for (sheet, ws) in model.workbook.worksheets.iter().enumerate() {
            let sheet = sheet as u32;
            for (row, col, cell) in ws.sheet_data.cells() {
                let key = (sheet, row, col);
                scratch.clear();
                let role = match &*cell {
                    Cell::CellFormula { f, .. } | Cell::ArrayFormula { f, .. } => {
                        if let Some((node, _)) = model
                            .parsed_formulas
                            .get(sheet as usize)
                            .and_then(|p| p.get(*f as usize))
                        {
                            resolver.formula(node, key, &mut scratch, &mut sums);
                        }
                        Role::Formula
                    }
                    Cell::SpillCell { a, .. } => {
                        scratch.push((sheet, a.0, a.1));
                        Role::Spill
                    }
                    _ => Role::Leaf,
                };
                let v = vertices.intern(key) as usize;
                vertices.roles[v] = role;
                if !scratch.is_empty() {
                    let reads = scratch.iter().map(|k| vertices.intern(*k)).collect();
                    vertices.reads[v] = reads;
                }
            }
        }
        let Interner {
            mut slots,
            keys: unordered,
            roles: unordered_roles,
            reads: unordered_reads,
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
        let mut offsets = Vec::with_capacity(n + 1);
        let mut edges: Vec<u32> = Vec::new();
        let mut inbound = vec![false; n];
        let mut nodes = Vec::with_capacity(n);
        offsets.push(0u32);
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
            for w in &list {
                inbound[*w as usize] = true;
            }
            let reads = Reads::from(
                list.iter()
                    .map(|w| addr(keys[*w as usize]))
                    .collect::<Vec<_>>(),
            );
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
        sums.sort_unstable();
        sums.dedup();
        Graph {
            index: slots,
            nodes,
            keys,
            roles,
            offsets,
            edges,
            inbound,
            sums,
        }
    }

    pub(crate) fn vertex(&self, key: Key) -> Option<usize> {
        self.index.get(&key).map(|i| *i as usize)
    }

    pub(crate) fn successors(&self, v: usize) -> &[u32] {
        &self.edges[self.offsets[v] as usize..self.offsets[v + 1] as usize]
    }

    pub(crate) fn len(&self) -> usize {
        self.nodes.len()
    }

    /// The reflexive transitive closure of `start`, materialized in address order.
    pub(crate) fn trace(&self, target: Addr, start: usize) -> LineageProof {
        let n = self.len();
        let mut seen = vec![0u64; n.div_ceil(64)];
        let mut stack = vec![start as u32];
        let mut found: Vec<u32> = Vec::new();
        seen[start / 64] |= 1 << (start % 64);
        while let Some(v) = stack.pop() {
            found.push(v);
            for &w in self.successors(v as usize) {
                let (word, bit) = (w as usize / 64, 1u64 << (w % 64));
                if seen[word] & bit == 0 {
                    seen[word] |= bit;
                    stack.push(w);
                }
            }
        }
        let mut nodes = Vec::with_capacity(found.len());
        if found.len() * 8 > seen.len() {
            for (word, bits) in seen.iter().enumerate() {
                let mut bits = *bits;
                while bits != 0 {
                    let v = word * 64 + bits.trailing_zeros() as usize;
                    nodes.push(self.nodes[v].clone());
                    bits &= bits - 1;
                }
            }
        } else {
            found.sort_unstable();
            nodes.extend(found.iter().map(|v| self.nodes[*v as usize].clone()));
        }
        LineageProof { target, nodes }
    }
}
