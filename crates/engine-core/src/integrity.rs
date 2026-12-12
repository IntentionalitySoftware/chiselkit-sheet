//! Workbook-wide integrity flags over the committed lineage graph.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::parser::{Node, Parser};
use engine_base::expressions::token::{OpSum, OpUnary, TokenType};
use engine_base::expressions::types::{CellReferenceRC, ParsedReference};
use engine_base::Model;

use crate::lineage::{self, FxMap, Rect, Values};
use crate::{Addr, CellValue, Certainty, IntegrityFlag, IntegrityKind, Key, LAST_ROW};

pub(crate) struct State<'a> {
    pub model: &'a Model<'static>,
    pub ids: &'a [u32],
    pub inputs: &'a BTreeMap<Key, Arc<str>>,
    pub values: &'a Values,
    /// Literals whose committed preimage was a stored formula.
    pub overrides: &'a BTreeSet<Key>,
}

/// The stored parse of a formula cell.
pub(crate) fn formula_node<'m>(
    model: &'m Model<'static>,
    (sheet, row, col): Key,
) -> Option<&'m Node> {
    let ws = model.workbook.worksheets.get(sheet as usize)?;
    let f = ws.cell(row, col)?.get_formula()?;
    model
        .parsed_formulas
        .get(sheet as usize)?
        .get(f as usize)
        .map(|(node, _)| node.as_ref())
}

/// A nonempty authored input that IronCalc did not store as a formula.
pub(crate) fn is_literal(
    model: &Model<'static>,
    inputs: &BTreeMap<Key, Arc<str>>,
    key: Key,
) -> bool {
    inputs.contains_key(&key) && formula_node(model, key).is_none()
}

impl State<'_> {
    fn addr(&self, (sheet, row, col): Key) -> Addr {
        (self.ids[sheet as usize], row, col)
    }

    fn literal(&self, key: Key) -> bool {
        is_literal(self.model, self.inputs, key)
    }

    pub(crate) fn flags(&self) -> Vec<IntegrityFlag> {
        let mut flags = BTreeSet::new();
        let mut flag = |kind, cells: Vec<Key>, certainty| {
            let mut cells: Vec<Addr> = cells.into_iter().map(|k| self.addr(k)).collect();
            cells.sort_unstable();
            flags.insert(IntegrityFlag {
                kind,
                cells,
                certainty,
            });
        };
        for key in self.overrides.iter().copied().chain(self.holes()) {
            flag(
                IntegrityKind::FormulaOverrideDetected,
                vec![key],
                Certainty::Exact,
            );
        }
        let graph = StaticGraph::build(self.model);
        for group in self.orphans(&graph) {
            flag(IntegrityKind::OrphanNumericRow, group, Certainty::Exact);
        }
        for component in graph.cycles() {
            flag(
                IntegrityKind::CircularReference,
                component,
                Certainty::Exact,
            );
        }
        flags.into_iter().collect()
    }

    /// Literals whose two neighbours on one axis are formulas with the same
    /// copy-relative template.
    fn holes(&self) -> Vec<Key> {
        let mut templates = Templates::new(self.model, self.inputs);
        let mut holes = Vec::new();
        for &(sheet, row, col) in self.inputs.keys() {
            if !self.literal((sheet, row, col)) {
                continue;
            }
            let hole = [(1, 0), (0, 1)].iter().any(|(dr, dc)| {
                let before = (sheet, row - dr, col - dc);
                let after = (sheet, row + dr, col + dc);
                before.1 >= 1 && before.2 >= 1 && templates.same(before, after)
            });
            if hole {
                holes.push((sheet, row, col));
            }
        }
        holes
    }

    /// Numeric literals just outside a statically known `SUM` rectangle,
    /// grouped per row, none of which any formula mentions.
    fn orphans(&self, graph: &StaticGraph) -> BTreeSet<Vec<Key>> {
        let mut groups: Vec<Vec<Key>> = Vec::new();
        let mut sums = graph.sums.clone();
        sums.sort_unstable();
        sums.dedup();
        for rect in &sums {
            for row in [rect.r1 - 1, rect.r2 + 1] {
                if !(1..=LAST_ROW).contains(&row) {
                    continue;
                }
                let numbers: Vec<Key> = self
                    .model
                    .workbook
                    .worksheets
                    .get(rect.sheet as usize)
                    .map(|ws| {
                        ws.sheet_data
                            .cells_in_row_between(row, rect.c1, rect.c2)
                            .map(|(col, _)| col)
                            .collect::<Vec<_>>()
                    })
                    .unwrap_or_default()
                    .into_iter()
                    .map(|col| (rect.sheet, row, col))
                    .filter(|key| {
                        self.literal(*key)
                            && matches!(self.values.get(key), Some(CellValue::Number(_)))
                    })
                    .collect();
                if !numbers.is_empty() {
                    groups.push(numbers);
                }
            }
        }
        let candidates: BTreeSet<Key> = groups.iter().flatten().copied().collect();
        let mentioned = graph.mentioned(&candidates);
        groups
            .into_iter()
            .filter(|numbers| !numbers.iter().any(|k| mentioned.contains(k)))
            .collect()
    }
}

/// The static graph of the committed formulas: an edge from each formula
/// to every formula inside a rectangle it mentions, every mentioned
/// rectangle, and every statically known `SUM` rectangle.
pub(crate) struct StaticGraph {
    keys: Vec<Key>,
    edges: Vec<Vec<u32>>,
    /// Every mentioned rectangle, by sheet.
    areas: FxMap<u32, Vec<Rect>>,
    sums: Vec<Rect>,
}

impl StaticGraph {
    /// Strongly connected components with more than one member or a
    /// self-edge: the static cycles. M3's integrity audit reports them and
    /// M5's evaluation pins every member to `#CIRC!`.
    pub(crate) fn cycles(&self) -> Vec<Vec<Key>> {
        lineage::cycles(self.keys.len(), |v| &self.edges[v], |_| true)
            .into_iter()
            .map(|members| {
                let mut keys: Vec<Key> = members.into_iter().map(|v| self.keys[v]).collect();
                keys.sort_unstable();
                keys
            })
            .collect()
    }

    pub(crate) fn build(model: &Model<'static>) -> StaticGraph {
        let mentions = lineage::static_mentions(model);
        let keys: Vec<Key> = mentions.iter().map(|(k, _)| *k).collect();
        // Formula vertices by sheet and row, columns ascending.
        let mut rows: FxMap<u32, BTreeMap<i32, Vec<(i32, u32)>>> = FxMap::default();
        for (v, &(sheet, row, col)) in keys.iter().enumerate() {
            rows.entry(sheet)
                .or_default()
                .entry(row)
                .or_default()
                .push((col, v as u32));
        }
        for sheet in rows.values_mut() {
            for cols in sheet.values_mut() {
                cols.sort_unstable();
            }
        }
        let mut edges = Vec::with_capacity(keys.len());
        let mut areas: FxMap<u32, Vec<Rect>> = FxMap::default();
        let mut sums = Vec::new();
        for (_, m) in mentions {
            let mut out: Vec<u32> = Vec::new();
            for rect in &m.areas {
                if let Some(sheet) = rows.get(&rect.sheet) {
                    for cols in sheet.range(rect.r1..=rect.r2).map(|(_, cols)| cols) {
                        let from = cols.partition_point(|(c, _)| *c < rect.c1);
                        out.extend(
                            cols[from..]
                                .iter()
                                .take_while(|(c, _)| *c <= rect.c2)
                                .map(|(_, v)| *v),
                        );
                    }
                }
                areas.entry(rect.sheet).or_default().push(*rect);
            }
            out.sort_unstable();
            out.dedup();
            edges.push(out);
            sums.extend(m.sums);
        }
        StaticGraph {
            keys,
            edges,
            areas,
            sums,
        }
    }

    /// The members of `cells` that some formula mentions.
    fn mentioned(&self, cells: &BTreeSet<Key>) -> BTreeSet<Key> {
        let mut found = BTreeSet::new();
        for &(sheet, row, col) in cells {
            if self.areas.get(&sheet).is_some_and(|areas| {
                areas
                    .iter()
                    .any(|r| r.r1 <= row && row <= r.r2 && r.c1 <= col && col <= r.c2)
            }) {
                found.insert((sheet, row, col));
            }
        }
        found
    }
}

/// One token of a canonical copy-relative template.
#[derive(PartialEq, Debug)]
enum Tok {
    Open(String),
    Close,
    /// Optional sheet qualifier (lowercase) and each axis as
    /// `(absolute, index)` or `(relative, index - formula position)`.
    Ref(Option<String>, bool, i32, bool, i32),
    Num(u64),
    Text(String),
    Atom(String),
    /// The authored text from the first character the lexer cannot read.
    Opaque(String),
}

type Template = Vec<Tok>;

/// Canonical copy-relative templates of stored formulas, computed once per
/// cell. A template is the authored operator tree: grouping parentheses
/// and whitespace are gone, unary plus keeps its operand, and a compact
/// range token is the same range operator over its two endpoints, as
/// authored, as `A1 : B1` or `(A1):B1`.
pub(crate) struct Templates<'a> {
    model: &'a Model<'static>,
    inputs: &'a BTreeMap<Key, Arc<str>>,
    parser: Parser<'static>,
    cache: FxMap<Key, Option<Arc<Template>>>,
}

impl<'a> Templates<'a> {
    pub(crate) fn new(model: &'a Model<'static>, inputs: &'a BTreeMap<Key, Arc<str>>) -> Self {
        Templates {
            model,
            inputs,
            parser: lineage::parser(model),
            cache: FxMap::default(),
        }
    }

    fn get(&mut self, key: Key) -> Option<Arc<Template>> {
        if let Some(t) = self.cache.get(&key) {
            return t.clone();
        }
        let template = formula_node(self.model, key).map(|_| {
            let raw: Arc<str> = match self.inputs.get(&key) {
                Some(raw) => raw.clone(),
                None => Arc::from(
                    self.model
                        .get_cell_formula(key.0, key.1, key.2)
                        .ok()
                        .flatten()
                        .unwrap_or_default()
                        .as_str(),
                ),
            };
            let sheet = self.model.workbook.worksheets[key.0 as usize].get_name();
            Arc::new(template(&mut self.parser, &raw, &sheet, key))
        });
        self.cache.insert(key, template.clone());
        template
    }

    /// Whether both cells are stored formulas with the same template.
    pub(crate) fn same(&mut self, a: Key, b: Key) -> bool {
        match (self.get(a), self.get(b)) {
            (Some(x), Some(y)) => x == y,
            _ => false,
        }
    }
}

/// A copy-relative axis.
fn axis(absolute: bool, index: i32, origin: i32) -> (bool, i32) {
    (absolute, if absolute { index } else { index - origin })
}

fn sheet_key(name: &Option<String>) -> Option<String> {
    name.as_ref().map(|s| s.to_lowercase())
}

/// The canonical template of the authored formula `raw` at `key`.
///
/// IronCalc's parser keeps every operator but drops a unary plus and stores
/// compact ranges with reordered corners. So the formula is parsed again
/// with each unary plus spelled as a minus, which the parser keeps as a node
/// over exactly the operand the plus had. Walking that tree in pre-order
/// meets the unary nodes in the order of their signs in the text and the
/// range nodes in the order of their range tokens, which restores both.
/// A formula that does not parse is compared by its copy-relative tokens.
fn template(parser: &mut Parser<'static>, raw: &str, sheet: &str, (_, row, col): Key) -> Template {
    let body = raw.strip_prefix('=').unwrap_or(raw);
    let (Ok(locale), Ok(language)) = (
        engine_base::locale::get_locale("en"),
        engine_base::language::get_language("en"),
    ) else {
        return vec![Tok::Atom(raw.to_string())];
    };
    let mut chars: Vec<char> = body.chars().collect();
    let mut lexer = Lexer::new(body, LexerMode::A1, locale, language);
    let mut signs: Vec<&'static str> = Vec::new();
    let mut ranges: Vec<[Tok; 2]> = Vec::new();
    let mut tokens = vec![Tok::Atom("tokens".into())];
    let mut operand_expected = true;
    let mut braces = 0usize;
    let mut lexed = true;
    loop {
        let start = lexer.get_position() as usize;
        let token = lexer.next_token();
        let position = lexer.get_position() as usize;
        match &token {
            TokenType::EOF => break,
            TokenType::Illegal(_) => {
                lexed = false;
                let rest: String = body.chars().skip(start).collect();
                tokens.push(Tok::Opaque(rest));
                break;
            }
            TokenType::Addition(op) if operand_expected && braces == 0 => {
                if *op == OpSum::Add {
                    signs.push("+");
                    match position.checked_sub(1).and_then(|p| chars.get_mut(p)) {
                        Some(c) if *c == '+' => *c = '-',
                        _ => lexed = false,
                    }
                } else {
                    signs.push("-");
                }
            }
            TokenType::LeftBrace => braces += 1,
            TokenType::RightBrace => braces = braces.saturating_sub(1),
            _ => {}
        }
        match &token {
            TokenType::Reference {
                sheet,
                row: r,
                column: c,
                absolute_column,
                absolute_row,
            } => {
                let (ar, r) = axis(*absolute_row, *r, row);
                let (ac, c) = axis(*absolute_column, *c, col);
                tokens.push(Tok::Ref(sheet_key(sheet), ar, r, ac, c));
            }
            TokenType::Range { sheet, left, right } => {
                let end = |qualifier: Option<String>, p: &ParsedReference| {
                    let (ar, r) = axis(p.absolute_row, p.row, row);
                    let (ac, c) = axis(p.absolute_column, p.column, col);
                    Tok::Ref(qualifier, ar, r, ac, c)
                };
                let pair = [end(sheet_key(sheet), left), end(None, right)];
                tokens.push(Tok::Open("range".into()));
                tokens.push(end(sheet_key(sheet), left));
                tokens.push(end(None, right));
                tokens.push(Tok::Close);
                ranges.push(pair);
            }
            TokenType::Ident(name) => tokens.push(Tok::Atom(name.to_uppercase())),
            other => tokens.push(Tok::Atom(format!("{other:?}"))),
        }
        operand_expected = matches!(
            token,
            TokenType::Addition(_)
                | TokenType::Product(_)
                | TokenType::Power
                | TokenType::Compare(_)
                | TokenType::And
                | TokenType::Comma
                | TokenType::Semicolon
                | TokenType::Colon
                | TokenType::At
                | TokenType::LeftParenthesis
        );
    }
    if !lexed {
        return tokens;
    }
    let rewritten: String = chars.into_iter().collect();
    let context = CellReferenceRC {
        sheet: sheet.to_string(),
        row,
        column: col,
    };
    let tree = parser.parse(&rewritten, &context);
    let mut walk = Walk {
        signs: signs.into_iter(),
        ranges: ranges.into_iter(),
        out: Vec::new(),
        ok: true,
    };
    walk.node(&tree);
    if walk.ok && walk.signs.next().is_none() && walk.ranges.next().is_none() {
        walk.out
    } else {
        tokens
    }
}

struct Walk {
    signs: std::vec::IntoIter<&'static str>,
    ranges: std::vec::IntoIter<[Tok; 2]>,
    out: Template,
    ok: bool,
}

impl Walk {
    fn open(&mut self, label: impl Into<String>, children: &[&Node]) {
        self.out.push(Tok::Open(label.into()));
        for child in children {
            self.node(child);
        }
        self.out.push(Tok::Close);
    }

    fn node(&mut self, node: &Node) {
        use Node::*;
        match node {
            ReferenceKind {
                sheet_name,
                absolute_row,
                absolute_column,
                row,
                column,
                ..
            } => self.out.push(Tok::Ref(
                sheet_key(sheet_name),
                *absolute_row,
                *row,
                *absolute_column,
                *column,
            )),
            RangeKind { .. } | WrongRangeKind { .. } => match self.ranges.next() {
                Some([a, b]) => {
                    self.out.push(Tok::Open("range".into()));
                    self.out.push(a);
                    self.out.push(b);
                    self.out.push(Tok::Close);
                }
                None => self.ok = false,
            },
            // Whether the qualifier names a tab is resolution, not authored
            // structure: compare by the qualifier as written, case-folded.
            WrongReferenceKind {
                sheet_name,
                absolute_row,
                absolute_column,
                row,
                column,
            } => self.out.push(Tok::Ref(
                sheet_key(sheet_name),
                *absolute_row,
                *row,
                *absolute_column,
                *column,
            )),
            OpRangeKind { left, right } => self.open("range", &[left, right]),
            OpIntersectKind { left, right } => self.open("intersect", &[left, right]),
            OpConcatenateKind { left, right } => self.open("&", &[left, right]),
            OpPowerKind { left, right } => self.open("^", &[left, right]),
            OpSumKind { kind, left, right } => self.open(format!("{kind:?}"), &[left, right]),
            OpProductKind { kind, left, right } => self.open(format!("{kind:?}"), &[left, right]),
            CompareKind { kind, left, right } => self.open(format!("{kind:?}"), &[left, right]),
            UnaryKind {
                kind: OpUnary::Minus,
                right,
            } => match self.signs.next() {
                Some(sign) => self.open(sign, &[right]),
                None => self.ok = false,
            },
            UnaryKind {
                kind: OpUnary::Percentage,
                right,
            } => self.open("%", &[right]),
            OpUnionKind(parts) => {
                self.out.push(Tok::Open("union".into()));
                for part in parts {
                    self.node(part);
                }
                self.out.push(Tok::Close);
            }
            FunctionKind { kind, args } => {
                self.out.push(Tok::Open(format!("fn {kind:?}")));
                for arg in args {
                    self.node(arg);
                }
                self.out.push(Tok::Close);
            }
            NamedFunctionKind { name, args, .. } => {
                self.out
                    .push(Tok::Open(format!("call {}", name.to_lowercase())));
                for arg in args {
                    self.node(arg);
                }
                self.out.push(Tok::Close);
            }
            // Parameter names are identifiers: their case is not structure.
            LambdaDefKind { parameters, body } => {
                let parameters: Vec<String> = parameters
                    .iter()
                    .map(|p| format!("{p:?}").to_lowercase())
                    .collect();
                self.open(format!("lambda {}", parameters.join(" ")), &[body])
            }
            LambdaCallKind { lambda, args } => {
                self.out.push(Tok::Open("apply".into()));
                self.node(lambda);
                for arg in args {
                    self.node(arg);
                }
                self.out.push(Tok::Close);
            }
            DefinedNameKind {
                name, scope, sheet, ..
            } => self.out.push(Tok::Atom(format!(
                "name {} {scope:?} {:?}",
                name.to_lowercase(),
                sheet.as_ref().map(|s| s.1.to_lowercase())
            ))),
            NamedVariableKind { name, .. } => self
                .out
                .push(Tok::Atom(format!("var {}", name.to_lowercase()))),
            TableNameKind(name) => self
                .out
                .push(Tok::Atom(format!("table {}", name.to_lowercase()))),
            ImplicitIntersection {
                automatic: true,
                child,
            } => self.node(child),
            ImplicitIntersection {
                automatic: false,
                child,
            } => self.open("@", &[child]),
            SpillRangeOperator { child } => self.open("#", &[child]),
            NumberKind(n) => self.out.push(Tok::Num(n.to_bits())),
            StringKind(s) => self.out.push(Tok::Text(s.clone())),
            BooleanKind(b) => self.out.push(Tok::Atom(format!("{b}"))),
            ErrorKind(e) => self.out.push(Tok::Atom(format!("{e}"))),
            ArrayKind(rows) => self.out.push(Tok::Atom(format!("{rows:?}"))),
            EmptyArgKind => self.out.push(Tok::Atom("empty".into())),
            ParseErrorKind { .. } => self.ok = false,
        }
    }
}
