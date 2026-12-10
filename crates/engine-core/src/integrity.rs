//! Workbook-wide integrity flags over the committed lineage graph.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use engine_base::expressions::lexer::{Lexer, LexerMode};
use engine_base::expressions::parser::Node;
use engine_base::expressions::token::{OpSum, TokenType};
use engine_base::Model;

use crate::lineage::{same_function, Graph, Role, Values};
use crate::{Addr, CellValue, IntegrityFlag, IntegrityKind, Key, LAST_ROW};

pub(crate) struct State<'a> {
    pub model: &'a Model<'static>,
    pub ids: &'a [u32],
    pub inputs: &'a BTreeMap<Key, Arc<str>>,
    pub values: &'a Values,
    pub graph: &'a Graph,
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
        let mut flag = |kind, cells: Vec<Key>| {
            let mut cells: Vec<Addr> = cells.into_iter().map(|k| self.addr(k)).collect();
            cells.sort_unstable();
            flags.insert(IntegrityFlag { kind, cells });
        };
        for key in self.overrides.iter().copied().chain(self.holes()) {
            flag(IntegrityKind::FormulaOverrideDetected, vec![key]);
        }
        for group in self.orphans() {
            flag(IntegrityKind::OrphanNumericRow, group);
        }
        for component in self.cycles() {
            flag(IntegrityKind::CircularReference, component);
        }
        flags.into_iter().collect()
    }

    /// Literals whose two neighbours on one axis are formulas with the same
    /// copy-relative template.
    fn holes(&self) -> Vec<Key> {
        let mut holes = Vec::new();
        for &(sheet, row, col) in self.inputs.keys() {
            if !self.literal((sheet, row, col)) {
                continue;
            }
            let hole = [(1, 0), (0, 1)].iter().any(|(dr, dc)| {
                let before = (sheet, row - dr, col - dc);
                let after = (sheet, row + dr, col + dc);
                before.1 >= 1 && before.2 >= 1 && self.same_template(before, after)
            });
            if hole {
                holes.push((sheet, row, col));
            }
        }
        holes
    }

    fn same_template(&self, a: Key, b: Key) -> bool {
        match (formula_node(self.model, a), formula_node(self.model, b)) {
            (Some(x), Some(y)) => {
                template_eq(x, y)
                    && authored(self.inputs.get(&a), a) == authored(self.inputs.get(&b), b)
            }
            _ => false,
        }
    }

    /// Numeric literals just outside a summed rectangle that nothing reads.
    fn orphans(&self) -> BTreeSet<Vec<Key>> {
        let mut groups = BTreeSet::new();
        for rect in &self.graph.sums {
            for row in [rect.r1 - 1, rect.r2 + 1] {
                if !(1..=LAST_ROW).contains(&row) {
                    continue;
                }
                let numbers: Vec<Key> = (rect.c1..=rect.c2)
                    .map(|col| (rect.sheet, row, col))
                    .filter(|key| {
                        self.literal(*key)
                            && matches!(self.values.get(key), Some(CellValue::Number(_)))
                    })
                    .collect();
                let read = numbers.iter().any(|key| {
                    self.graph
                        .vertex(*key)
                        .is_some_and(|v| self.graph.inbound[v])
                });
                if !numbers.is_empty() && !read {
                    groups.insert(numbers);
                }
            }
        }
        groups
    }

    /// Strongly connected components of formula and spill vertices that
    /// have more than one member or a self-edge (iterative Tarjan).
    fn cycles(&self) -> Vec<Vec<Key>> {
        let g = self.graph;
        let n = g.len();
        const UNSEEN: u32 = u32::MAX;
        let mut order = vec![UNSEEN; n];
        let mut low = vec![0u32; n];
        let mut on_stack = vec![false; n];
        let mut stack: Vec<usize> = Vec::new();
        let mut calls: Vec<(usize, usize)> = Vec::new();
        let mut counter = 0u32;
        let mut components = Vec::new();
        let inner = |v: usize| g.roles[v] != Role::Leaf;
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
                let successors = g.successors(v);
                if *pos < successors.len() {
                    let w = successors[*pos] as usize;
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
                    let cyclic = members.len() > 1 || g.successors(v).contains(&(v as u32));
                    if cyclic {
                        components.push(members.into_iter().map(|w| g.keys[w]).collect());
                    }
                }
            }
        }
        components
    }
}

/// Copy-relative template equality of two stored parses. IronCalc keeps
/// relative axes as offsets from the formula's own cell and absolute axes as
/// indexes, drops grouping parentheses and whitespace, and identifies
/// functions; sheet qualifiers and names compare without case. Range
/// endpoints compare as authored, see [`authored`].
fn template_eq(a: &Node, b: &Node) -> bool {
    use Node::*;
    let sheet_eq = |x: &Option<String>, y: &Option<String>| match (x, y) {
        (Some(x), Some(y)) => x.to_lowercase() == y.to_lowercase(),
        (None, None) => true,
        _ => false,
    };
    let all = |x: &[Node], y: &[Node]| {
        x.len() == y.len() && x.iter().zip(y).all(|(x, y)| template_eq(x, y))
    };
    match (a, b) {
        (
            ReferenceKind {
                sheet_name: s1,
                absolute_row: ar1,
                absolute_column: ac1,
                row: r1,
                column: c1,
                ..
            },
            ReferenceKind {
                sheet_name: s2,
                absolute_row: ar2,
                absolute_column: ac2,
                row: r2,
                column: c2,
                ..
            },
        ) => sheet_eq(s1, s2) && (ar1, ac1, r1, c1) == (ar2, ac2, r2, c2),
        (RangeKind { sheet_name: s1, .. }, RangeKind { sheet_name: s2, .. }) => sheet_eq(s1, s2),
        (FunctionKind { args: x, .. }, FunctionKind { args: y, .. }) => {
            same_function(a, b) && all(x, y)
        }
        (
            DefinedNameKind {
                name: n1,
                scope: p1,
                sheet: q1,
                ..
            },
            DefinedNameKind {
                name: n2,
                scope: p2,
                sheet: q2,
                ..
            },
        ) => {
            n1.to_lowercase() == n2.to_lowercase()
                && p1 == p2
                && sheet_eq(
                    &q1.as_ref().map(|q| q.1.clone()),
                    &q2.as_ref().map(|q| q.1.clone()),
                )
        }
        (
            OpSumKind {
                kind: k1,
                left: l1,
                right: r1,
            },
            OpSumKind {
                kind: k2,
                left: l2,
                right: r2,
            },
        ) => k1 == k2 && template_eq(l1, l2) && template_eq(r1, r2),
        (
            OpProductKind {
                kind: k1,
                left: l1,
                right: r1,
            },
            OpProductKind {
                kind: k2,
                left: l2,
                right: r2,
            },
        ) => k1 == k2 && template_eq(l1, l2) && template_eq(r1, r2),
        (
            CompareKind {
                kind: k1,
                left: l1,
                right: r1,
            },
            CompareKind {
                kind: k2,
                left: l2,
                right: r2,
            },
        ) => k1 == k2 && template_eq(l1, l2) && template_eq(r1, r2),
        (
            OpPowerKind {
                left: l1,
                right: r1,
            },
            OpPowerKind {
                left: l2,
                right: r2,
            },
        )
        | (
            OpConcatenateKind {
                left: l1,
                right: r1,
            },
            OpConcatenateKind {
                left: l2,
                right: r2,
            },
        )
        | (
            OpRangeKind {
                left: l1,
                right: r1,
            },
            OpRangeKind {
                left: l2,
                right: r2,
            },
        )
        | (
            OpIntersectKind {
                left: l1,
                right: r1,
            },
            OpIntersectKind {
                left: l2,
                right: r2,
            },
        ) => template_eq(l1, l2) && template_eq(r1, r2),
        (
            UnaryKind {
                kind: k1,
                right: r1,
            },
            UnaryKind {
                kind: k2,
                right: r2,
            },
        ) => k1 == k2 && template_eq(r1, r2),
        (OpUnionKind(x), OpUnionKind(y)) => all(x, y),
        (
            ImplicitIntersection {
                automatic: x1,
                child: c1,
            },
            ImplicitIntersection {
                automatic: x2,
                child: c2,
            },
        ) => x1 == x2 && template_eq(c1, c2),
        (SpillRangeOperator { child: c1 }, SpillRangeOperator { child: c2 }) => template_eq(c1, c2),
        _ => a == b,
    }
}

type Axis = (bool, i32);

/// What IronCalc's stored parse loses from the authored text: the positions
/// of unary plus signs among the tokens other than parentheses, and each
/// range token's endpoints as written, copy-relative to `(row, col)`. The
/// parser drops a unary plus and reorders reversed range corners per axis.
fn authored(raw: Option<&Arc<str>>, (_, row, col): Key) -> (Vec<usize>, Vec<[Axis; 4]>) {
    let mut ranges = Vec::new();
    let Some(raw) = raw else {
        return (Vec::new(), ranges);
    };
    let axis = |absolute: bool, index: i32, origin: i32| {
        (absolute, if absolute { index } else { index - origin })
    };
    let (Ok(locale), Ok(language)) = (
        engine_base::locale::get_locale("en"),
        engine_base::language::get_language("en"),
    ) else {
        return (Vec::new(), ranges);
    };
    let body = raw.strip_prefix('=').unwrap_or(raw);
    let mut lexer = Lexer::new(body, LexerMode::A1, locale, language);
    let mut positions = Vec::new();
    let mut operand_expected = true;
    let mut i = 0;
    loop {
        let token = lexer.next_token();
        match token {
            TokenType::EOF | TokenType::Illegal(_) => break,
            TokenType::LeftParenthesis => {
                operand_expected = true;
                continue;
            }
            TokenType::RightParenthesis => {
                operand_expected = false;
                continue;
            }
            TokenType::Addition(OpSum::Add) if operand_expected => positions.push(i),
            TokenType::Range {
                ref left,
                ref right,
                ..
            } => ranges.push([
                axis(left.absolute_row, left.row, row),
                axis(left.absolute_column, left.column, col),
                axis(right.absolute_row, right.row, row),
                axis(right.absolute_column, right.column, col),
            ]),
            _ => {}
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
        );
        i += 1;
    }
    (positions, ranges)
}
