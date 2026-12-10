//! Static cycle membership, decided before evaluation.
//!
//! The dependency graph has one node per formula cell. A formula has an edge
//! to every formula cell its references name, with every branch of IF,
//! CHOOSE, IFERROR, ... counted, and to the anchor of every spill cell they
//! name. The arguments of functions that look at a reference but never at
//! its value (ROW, COLUMN, ROWS, COLUMNS, ISREF, ISFORMULA, FORMULATEXT,
//! SHEET, SHEETS, AREAS, and the base of OFFSET) are not edges. The members
//! of every strongly connected component with more than one cell, or with a
//! cell that reads itself, are circular. The answer is a function of the
//! formulas alone: not of values, of the order cells are visited in, or of
//! the stack the evaluation has, so it is the same on every host.

use std::collections::{BTreeMap, HashMap};

use crate::evaluation::{CellKey, KeyBuild};
use crate::expressions::parser::Node;
use crate::expressions::types::CellReferenceIndex;
use crate::functions::Function;
use crate::model::Model;
use crate::names::ParsedDefinedName;
use crate::types::Cell;

/// `(sheet, row1, column1, row2, column2)`, with `row1 <= row2` and
/// `column1 <= column2`.
type Area = (u32, i32, i32, i32, i32);

/// How deep defined names may refer to defined names before the walk stops
/// following them.
const MAX_NAME_DEPTH: usize = 16;

/// Formula and spill cells of one sheet, by column and then row, each with
/// the node it stands for.
type SheetIndex = BTreeMap<i32, BTreeMap<i32, u32>>;

impl Model<'_> {
    /// The formula cells that lie on a cycle of the static dependency graph,
    /// in natural order. `formulas` is every formula cell, in natural order.
    pub(crate) fn static_cycle_members(&self, formulas: &[CellReferenceIndex]) -> Vec<CellKey> {
        let mut node_of: HashMap<CellKey, u32, KeyBuild> = HashMap::default();
        for (index, cell) in formulas.iter().enumerate() {
            node_of.insert((cell.sheet, cell.row, cell.column), index as u32);
        }
        let mut index: HashMap<u32, SheetIndex> = HashMap::new();
        for (sheet, worksheet) in self.workbook.worksheets.iter().enumerate() {
            let sheet = sheet as u32;
            if worksheet.shared_formulas.is_empty() {
                continue;
            }
            for (row, column, cell) in worksheet.sheet_data.cells() {
                let node = match &*cell {
                    Cell::CellFormula { .. } | Cell::ArrayFormula { .. } => {
                        node_of.get(&(sheet, row, column)).copied()
                    }
                    Cell::SpillCell { a, .. } => node_of.get(&(sheet, a.0, a.1)).copied(),
                    _ => None,
                };
                if let Some(node) = node {
                    index
                        .entry(sheet)
                        .or_default()
                        .entry(column)
                        .or_default()
                        .insert(row, node);
                }
            }
        }
        let mut edges: Vec<Vec<u32>> = Vec::with_capacity(formulas.len());
        let mut areas = Vec::new();
        for &cell in formulas {
            areas.clear();
            if let Some(f) = self.formula_index(cell) {
                let node = &self.parsed_formulas[cell.sheet as usize][f as usize].0;
                self.collect_areas(node, cell, &mut areas, 0);
            }
            let mut targets = Vec::new();
            for &(sheet, row1, column1, row2, column2) in &areas {
                let Some(columns) = index.get(&sheet) else {
                    continue;
                };
                for (_, rows) in columns.range(column1..=column2) {
                    targets.extend(rows.range(row1..=row2).map(|(_, node)| *node));
                }
            }
            targets.sort_unstable();
            targets.dedup();
            edges.push(targets);
        }
        let members = strongly_connected_members(&edges);
        formulas
            .iter()
            .zip(members)
            .filter(|(_, member)| *member)
            .map(|(cell, _)| (cell.sheet, cell.row, cell.column))
            .collect()
    }

    fn formula_index(&self, cell: CellReferenceIndex) -> Option<i32> {
        match self.fetch_cell(cell).as_deref() {
            Some(Cell::CellFormula { f, .. }) | Some(Cell::ArrayFormula { f, .. }) => Some(*f),
            _ => None,
        }
    }

    /// Every area the formula names, as it would be read from `cell`.
    fn collect_areas(&self, root: &Node, cell: CellReferenceIndex, out: &mut Vec<Area>, depth: usize) {
        let mut work: Vec<&Node> = vec![root];
        while let Some(node) = work.pop() {
            match node {
                Node::ReferenceKind {
                    sheet_index,
                    absolute_row,
                    absolute_column,
                    row,
                    column,
                    ..
                } => {
                    let row = if *absolute_row { *row } else { *row + cell.row };
                    let column = if *absolute_column { *column } else { *column + cell.column };
                    out.push((*sheet_index, row, column, row, column));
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
                    let r1 = if *absolute_row1 { *row1 } else { *row1 + cell.row };
                    let c1 = if *absolute_column1 { *column1 } else { *column1 + cell.column };
                    let r2 = if *absolute_row2 { *row2 } else { *row2 + cell.row };
                    let c2 = if *absolute_column2 { *column2 } else { *column2 + cell.column };
                    out.push((*sheet_index, r1.min(r2), c1.min(c2), r1.max(r2), c1.max(c2)));
                }
                Node::FunctionKind { kind, args } => {
                    let skip_references = matches!(
                        kind,
                        Function::Row
                            | Function::Column
                            | Function::Rows
                            | Function::Columns
                            | Function::Isref
                            | Function::Isformula
                            | Function::Formulatext
                            | Function::Sheet
                            | Function::Sheets
                            | Function::Areas
                    );
                    for (position, arg) in args.iter().enumerate() {
                        let reference_only = skip_references
                            || (matches!(kind, Function::Offset) && position == 0);
                        if reference_only && is_plain_reference(arg) {
                            continue;
                        }
                        work.push(arg);
                    }
                }
                Node::DefinedNameKind { name, scope, .. } => {
                    if depth >= MAX_NAME_DEPTH {
                        continue;
                    }
                    let found = self
                        .parsed_defined_names
                        .iter()
                        .find(|((s, n), _)| s == scope && n.eq_ignore_ascii_case(name))
                        .map(|(_, parsed)| parsed);
                    match found {
                        Some(ParsedDefinedName::CellReference(r)) => {
                            out.push((r.sheet, r.row, r.column, r.row, r.column));
                        }
                        Some(ParsedDefinedName::RangeReference(range)) => {
                            let (l, r) = (range.left, range.right);
                            out.push((
                                l.sheet,
                                l.row.min(r.row),
                                l.column.min(r.column),
                                l.row.max(r.row),
                                l.column.max(r.column),
                            ));
                        }
                        Some(ParsedDefinedName::Formula(formula)) => {
                            self.collect_areas(formula, cell, out, depth + 1);
                        }
                        _ => {}
                    }
                }
                Node::OpRangeKind { left, right }
                | Node::OpIntersectKind { left, right }
                | Node::OpConcatenateKind { left, right }
                | Node::OpSumKind { left, right, .. }
                | Node::OpProductKind { left, right, .. }
                | Node::OpPowerKind { left, right }
                | Node::CompareKind { left, right, .. } => {
                    work.push(right);
                    work.push(left);
                }
                Node::OpUnionKind(nodes) => work.extend(nodes.iter()),
                Node::LambdaDefKind { body, .. } => work.push(body),
                Node::LambdaCallKind { lambda, args } => {
                    work.push(lambda);
                    work.extend(args.iter());
                }
                Node::NamedFunctionKind { args, .. } => work.extend(args.iter()),
                Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
                    work.push(child)
                }
                Node::UnaryKind { right, .. } => work.push(right),
                Node::BooleanKind(_)
                | Node::NumberKind(_)
                | Node::StringKind(_)
                | Node::WrongReferenceKind { .. }
                | Node::WrongRangeKind { .. }
                | Node::ArrayKind(_)
                | Node::TableNameKind(_)
                | Node::NamedVariableKind { .. }
                | Node::ErrorKind(_)
                | Node::ParseErrorKind { .. }
                | Node::EmptyArgKind => {}
            }
        }
    }
}

fn is_plain_reference(node: &Node) -> bool {
    matches!(
        node,
        Node::ReferenceKind { .. } | Node::RangeKind { .. } | Node::DefinedNameKind { .. }
    )
}

/// For every node, whether it lies on a cycle: Tarjan's algorithm, with an
/// explicit stack so that a long chain does not use the stack of the thread.
fn strongly_connected_members(edges: &[Vec<u32>]) -> Vec<bool> {
    const UNSEEN: u32 = u32::MAX;
    let n = edges.len();
    let mut order = vec![UNSEEN; n];
    let mut low = vec![0u32; n];
    let mut on_stack = vec![false; n];
    let mut stack: Vec<u32> = Vec::new();
    let mut member = vec![false; n];
    let mut next = 0u32;
    // (node, next edge to look at)
    let mut calls: Vec<(u32, usize)> = Vec::new();
    for start in 0..n as u32 {
        if order[start as usize] != UNSEEN {
            continue;
        }
        calls.push((start, 0));
        order[start as usize] = next;
        low[start as usize] = next;
        next += 1;
        stack.push(start);
        on_stack[start as usize] = true;
        while let Some(&mut (v, ref mut i)) = calls.last_mut() {
            let vu = v as usize;
            if *i < edges[vu].len() {
                let w = edges[vu][*i];
                *i += 1;
                let wu = w as usize;
                if w == v {
                    member[vu] = true;
                } else if order[wu] == UNSEEN {
                    order[wu] = next;
                    low[wu] = next;
                    next += 1;
                    stack.push(w);
                    on_stack[wu] = true;
                    calls.push((w, 0));
                } else if on_stack[wu] {
                    low[vu] = low[vu].min(order[wu]);
                }
                continue;
            }
            calls.pop();
            if let Some(&(parent, _)) = calls.last() {
                let pu = parent as usize;
                low[pu] = low[pu].min(low[vu]);
            }
            if low[vu] == order[vu] {
                let mut component = Vec::new();
                loop {
                    let w = stack.pop().expect("Tarjan stack");
                    on_stack[w as usize] = false;
                    component.push(w);
                    if w == v {
                        break;
                    }
                }
                if component.len() > 1 {
                    for w in component {
                        member[w as usize] = true;
                    }
                }
            }
        }
    }
    member
}
