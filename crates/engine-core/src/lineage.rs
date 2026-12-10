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
use engine_base::number_format::{number_to_text, to_excel_precision};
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
        for r in self.r1..=self.r2 {
            for c in self.c1..=self.c2 {
                reads.push((self.sheet, r, c));
            }
        }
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
    /// Outside what is resolved without an evaluator: arrays, unlisted functions.
    Unknown,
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
                .ok_or_else(|| Sv::Err("#VALUE!".into())),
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
                _ => Err(Sv::Err("#VALUE!".into())),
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
    Sum,
    Abs,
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
            ("SUM(1)", Fun::Sum),
            ("ABS(1)", Fun::Abs),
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
        let mut parser = new_parser_english(worksheets, defined, HashMap::new());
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
        self.collect(node, ctx, reads, sums, false);
    }

    fn value(&self, key: Key) -> Sv {
        Sv::of(self.values.get(&key))
    }

    fn area(&mut self, node: &Node, ctx: Ctx, reads: &mut Vec<Key>) -> Ref {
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
                let a = self.endpoint(left, ctx, reads);
                let b = self.endpoint(right, ctx, reads);
                Ref::Area(match (a, b) {
                    (Some(a), Some(b)) if a.single() && b.single() && a.sheet == b.sheet => {
                        Rect::new(a.sheet, a.r1, a.c1, b.r1, b.c1)
                    }
                    _ => None,
                })
            }
            Node::OpIntersectKind { left, right } => {
                let a = self.endpoint(left, ctx, reads);
                let b = self.endpoint(right, ctx, reads);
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
                Some(NameDef::Expr(expr)) => self.area(&expr, ctx, reads),
                None => Ref::Area(None),
            },
            Node::ImplicitIntersection { child, .. } => match self.area(child, ctx, reads) {
                Ref::Area(Some(r)) => Ref::Area(intersect(r, ctx)),
                other => other,
            },
            Node::SpillRangeOperator { child } => match self.area(child, ctx, reads) {
                Ref::Area(Some(r)) if r.single() => Ref::Area(self.spill_range(r)),
                Ref::Area(_) => Ref::Area(None),
                Ref::No => Ref::No,
            },
            Node::FunctionKind { args, .. } => match self.functions.of(node) {
                Fun::Indirect => Ref::Area(self.indirect(args, ctx, reads)),
                Fun::Offset => Ref::Area(self.offset(args, ctx, reads)),
                _ => Ref::No,
            },
            _ => Ref::No,
        }
    }

    /// One end of a range or intersection operator. An expression that is
    /// not a reference still contributes its reads.
    fn endpoint(&mut self, node: &Node, ctx: Ctx, reads: &mut Vec<Key>) -> Option<Rect> {
        match self.area(node, ctx, reads) {
            Ref::Area(area) => area,
            Ref::No => {
                self.collect(node, ctx, reads, &mut Vec::new(), false);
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

    fn indirect(&mut self, args: &[Node], ctx: Ctx, reads: &mut Vec<Key>) -> Option<Rect> {
        if args.is_empty() || args.len() > 2 {
            return None;
        }
        let text = self.scalar(&args[0], ctx, reads).text().ok()?;
        if args.len() == 2 && !self.scalar(&args[1], ctx, reads).truth().ok()? {
            return None;
        }
        self.reference_text(&text, Some(ctx.sheet)).flatten()
    }

    /// `OFFSET` the way IronCalc computes it. The base supplies coordinates
    /// only; offsets and dimensions are read until the first error.
    fn offset(&mut self, args: &[Node], ctx: Ctx, reads: &mut Vec<Key>) -> Option<Rect> {
        if !(3..=5).contains(&args.len()) {
            return None;
        }
        let base = match self.area(&args[0], ctx, reads) {
            Ref::Area(area) => area?,
            Ref::No => {
                self.collect(&args[0], ctx, reads, &mut Vec::new(), false);
                return None;
            }
        };
        let mut dims = Vec::with_capacity(4);
        for arg in &args[1..] {
            dims.push(self.scalar(arg, ctx, reads).number().ok()?);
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

    fn scalar(&mut self, node: &Node, ctx: Ctx, reads: &mut Vec<Key>) -> Sv {
        match self.area(node, ctx, reads) {
            Ref::Area(None) => return Sv::Err("#REF!".into()),
            Ref::Area(Some(r)) if r.single() => {
                let key = (r.sheet, r.r1, r.c1);
                reads.push(key);
                return self.value(key);
            }
            Ref::Area(Some(r)) => {
                r.push_members(reads);
                return Sv::Unknown;
            }
            Ref::No => {}
        }
        match node {
            Node::NumberKind(n) => Sv::Num(*n),
            Node::StringKind(s) => Sv::Text(s.replace("\"\"", "\"")),
            Node::BooleanKind(b) => Sv::Bool(*b),
            Node::ErrorKind(e) => Sv::Err(e.to_string()),
            Node::EmptyArgKind => Sv::Blank,
            Node::UnaryKind { kind, right } => {
                let v = self.scalar(right, ctx, reads);
                match v.number() {
                    Ok(n) => Sv::Num(match kind {
                        OpUnary::Minus => -n,
                        OpUnary::Percentage => n / 100.0,
                    }),
                    Err(e) => e,
                }
            }
            Node::OpSumKind { kind, left, right } => {
                let op = match kind {
                    OpSum::Add => |a: f64, b: f64| a + b,
                    OpSum::Minus => |a: f64, b: f64| a - b,
                };
                self.arithmetic(left, right, ctx, reads, op)
            }
            Node::OpProductKind { kind, left, right } => match kind {
                OpProduct::Times => self.arithmetic(left, right, ctx, reads, |a, b| a * b),
                OpProduct::Divide => {
                    let a = self.scalar(left, ctx, reads);
                    let b = self.scalar(right, ctx, reads);
                    match (a.number(), b.number()) {
                        (Ok(_), Ok(0.0)) => Sv::Err("#DIV/0!".into()),
                        (Ok(a), Ok(b)) => finite(a / b),
                        (Err(e), _) | (_, Err(e)) => e,
                    }
                }
            },
            Node::OpPowerKind { left, right } => {
                self.arithmetic(left, right, ctx, reads, f64::powf)
            }
            Node::CompareKind { kind, left, right } => {
                let a = self.scalar(left, ctx, reads);
                let b = self.scalar(right, ctx, reads);
                match (&a, &b) {
                    (Sv::Err(_), _) | (_, Sv::Unknown) => a,
                    (_, Sv::Err(_)) | (Sv::Unknown, _) => b,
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
                let a = self.scalar(left, ctx, reads);
                let b = self.scalar(right, ctx, reads);
                match (a.text(), b.text()) {
                    (Ok(a), Ok(b)) => Sv::Text(a + &b),
                    (Err(e), _) | (_, Err(e)) => e,
                }
            }
            Node::DefinedNameKind { formula, scope, .. } => match self.name(formula, *scope) {
                Some(NameDef::Expr(expr)) => self.scalar(&expr, ctx, reads),
                _ => Sv::Err("#NAME?".into()),
            },
            Node::FunctionKind { args, .. } => match self.functions.of(node) {
                Fun::Abs if args.len() == 1 => match self.scalar(&args[0], ctx, reads).number() {
                    Ok(n) => Sv::Num(n.abs()),
                    Err(e) => e,
                },
                Fun::If if args.len() == 2 || args.len() == 3 => {
                    match self.scalar(&args[0], ctx, reads).truth() {
                        Ok(true) => self.scalar(&args[1], ctx, reads),
                        Ok(false) if args.len() == 3 => self.scalar(&args[2], ctx, reads),
                        Ok(false) => Sv::Bool(false),
                        Err(Sv::Unknown) => {
                            for arm in &args[1..] {
                                self.collect(arm, ctx, reads, &mut Vec::new(), false);
                            }
                            Sv::Unknown
                        }
                        Err(e) => e,
                    }
                }
                _ => {
                    self.collect(node, ctx, reads, &mut Vec::new(), false);
                    Sv::Unknown
                }
            },
            _ => {
                self.collect(node, ctx, reads, &mut Vec::new(), false);
                Sv::Unknown
            }
        }
    }

    fn arithmetic(
        &mut self,
        left: &Node,
        right: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        op: impl Fn(f64, f64) -> f64,
    ) -> Sv {
        let a = self.scalar(left, ctx, reads);
        let b = self.scalar(right, ctx, reads);
        match (a.number(), b.number()) {
            (Ok(a), Ok(b)) => finite(op(a, b)),
            (Err(e), _) | (_, Err(e)) => e,
        }
    }

    fn collect(
        &mut self,
        node: &Node,
        ctx: Ctx,
        reads: &mut Vec<Key>,
        sums: &mut Vec<Rect>,
        sum_arg: bool,
    ) {
        match self.area(node, ctx, reads) {
            Ref::Area(Some(r)) => {
                r.push_members(reads);
                if sum_arg {
                    sums.push(r);
                }
                return;
            }
            Ref::Area(None) => return,
            Ref::No => {}
        }
        match node {
            Node::FunctionKind { args, .. } => match self.functions.of(node) {
                Fun::If if !args.is_empty() => match self.scalar(&args[0], ctx, reads).truth() {
                    Ok(true) => {
                        if let Some(arm) = args.get(1) {
                            self.collect(arm, ctx, reads, sums, false);
                        }
                    }
                    Ok(false) => {
                        if let Some(arm) = args.get(2) {
                            self.collect(arm, ctx, reads, sums, false);
                        }
                    }
                    Err(Sv::Unknown) => {
                        for arm in &args[1..] {
                            self.collect(arm, ctx, reads, sums, false);
                        }
                    }
                    Err(_) => {}
                },
                Fun::Choose if !args.is_empty() => {
                    match self.scalar(&args[0], ctx, reads).number() {
                        Ok(n) => {
                            let i = n.trunc();
                            if i >= 1.0 && (i as usize) < args.len() {
                                self.collect(&args[i as usize], ctx, reads, sums, false);
                            }
                        }
                        Err(Sv::Unknown) => {
                            for arm in &args[1..] {
                                self.collect(arm, ctx, reads, sums, false);
                            }
                        }
                        Err(_) => {}
                    }
                }
                fun @ (Fun::IfError | Fun::IfNa) if args.len() == 2 => {
                    self.collect(&args[0], ctx, reads, sums, false);
                    let fallback = match self.scalar(&args[0], ctx, &mut Vec::new()) {
                        Sv::Unknown => true,
                        Sv::Err(e) => fun == Fun::IfError || e == "#N/A",
                        _ => false,
                    };
                    if fallback {
                        self.collect(&args[1], ctx, reads, sums, false);
                    }
                }
                Fun::Sum => {
                    for arg in args {
                        self.collect(arg, ctx, reads, sums, true);
                    }
                }
                Fun::Coordinates => {
                    for arg in args {
                        if let Ref::No = self.area(arg, ctx, reads) {
                            self.collect(arg, ctx, reads, sums, false);
                        }
                    }
                }
                _ => {
                    for arg in args {
                        self.collect(arg, ctx, reads, sums, false);
                    }
                }
            },
            Node::DefinedNameKind { formula, scope, .. } => {
                if let Some(NameDef::Expr(expr)) = self.name(formula, *scope) {
                    self.collect(&expr, ctx, reads, sums, false);
                }
            }
            Node::OpUnionKind(parts) => {
                for part in parts {
                    self.collect(part, ctx, reads, sums, sum_arg);
                }
            }
            Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
                self.collect(child, ctx, reads, sums, false)
            }
            Node::OpSumKind { left, right, .. }
            | Node::OpProductKind { left, right, .. }
            | Node::OpPowerKind { left, right }
            | Node::CompareKind { left, right, .. }
            | Node::OpConcatenateKind { left, right }
            | Node::OpRangeKind { left, right }
            | Node::OpIntersectKind { left, right } => {
                self.collect(left, ctx, reads, sums, false);
                self.collect(right, ctx, reads, sums, false);
            }
            Node::UnaryKind { right, .. } => self.collect(right, ctx, reads, sums, false),
            Node::LambdaDefKind { body, .. } => self.collect(body, ctx, reads, sums, false),
            Node::LambdaCallKind { lambda, args } => {
                self.collect(lambda, ctx, reads, sums, false);
                for arg in args {
                    self.collect(arg, ctx, reads, sums, false);
                }
            }
            Node::NamedFunctionKind { args, .. } => {
                for arg in args {
                    self.collect(arg, ctx, reads, sums, false);
                }
            }
            _ => {}
        }
    }
}

fn finite(n: f64) -> Sv {
    if n.is_finite() {
        Sv::Num(n)
    } else {
        Sv::Err("#NUM!".into())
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
