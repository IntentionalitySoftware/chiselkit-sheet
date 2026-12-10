//! Cycle membership decided from the formulas, before evaluation (spike).
//!
//! The dependency graph has one node per formula cell. A formula has an edge
//! to every formula cell its references name, and to the anchor of every
//! spill cell they name. The arguments of functions that look at a reference
//! but never at its value (ROW, COLUMN, ROWS, COLUMNS, ISREF, ISFORMULA,
//! FORMULATEXT, SHEET, SHEETS, AREAS, and the base of OFFSET) are not edges.
//! An IF or CHOOSE whose selector is a literal only has edges in the branch
//! it selects.
//!
//! The members of every strongly connected component with more than one
//! cell, or with a cell that reads itself, are circular, with one exception:
//! a **guard** is an IF or CHOOSE inside the component whose selector reads
//! nothing in the component and calls nothing volatile or dynamic. Its value
//! is known before the component runs, so the edges in branches it does not
//! select are dropped and the component is split again. Components are
//! resolved in dependency order, one full evaluation per level of
//! components that wait on guards, so a selector is read only once
//! everything it reads is final.
//!
//! Every step is a function of the formulas and of values computed by
//! evaluations in which no cycle is ever closed, so the answer does not
//! depend on the order cells are visited in or on the stack of the host.

use std::collections::{BTreeMap, HashMap};

use crate::calc_result::CalcResult;
use crate::cast::NumberOrArray;
use crate::evaluation::{CellKey, KeyBuild};
use crate::expressions::parser::Node;
use crate::expressions::token::Error;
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

#[derive(Clone, Copy, PartialEq, Eq)]
enum GuardKind {
    If,
    Choose,
    /// IFERROR (any error) or IFNA (#N/A only): the fallback is branch 0.
    IfError { na_only: bool },
}

/// An IF, CHOOSE, IFERROR or IFNA whose selector is not a literal.
struct Guard {
    kind: GuardKind,
    /// The formula it is in.
    owner: u32,
    selector: Node,
    /// The formula cells the selector names.
    targets: Vec<u32>,
    /// Calls nothing volatile or dynamic.
    pure: bool,
}

/// Which branches a guard selects.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Selected {
    One(u32),
    None,
    All,
}

/// The branches an edge sits in: `paths[p] = (parent, guard, branch)`, with
/// path 0 the formula itself.
struct Graph {
    edges: Vec<Vec<(u32, u32)>>,
    paths: Vec<(u32, u32, u32)>,
    guards: Vec<Guard>,
}

impl Model<'_> {
    /// Evaluates every formula with the cycles found from the formulas. See
    /// the module.
    pub(crate) fn evaluate_static_cycles(
        &mut self,
        formulas: &[CellReferenceIndex],
        spills: Vec<(CellReferenceIndex, Cell)>,
    ) {
        let graph = self.static_graph(formulas);
        let plain: Vec<Vec<u32>> = graph
            .edges
            .iter()
            .map(|e| e.iter().map(|(t, _)| *t).collect())
            .collect();
        let (component, comps) = components(&plain, None);
        let components = comps;
        let cyclic: Vec<bool> = components
            .iter()
            .map(|c| c.len() > 1 || plain[c[0] as usize].contains(&c[0]))
            .collect();
        // The guards of a cyclic component that can be read before it runs.
        let mut guards_of: Vec<Vec<u32>> = vec![Vec::new(); components.len()];
        for (g, guard) in graph.guards.iter().enumerate() {
            let c = component[guard.owner as usize] as usize;
            if cyclic[c]
                && guard.pure
                && guard.targets.iter().all(|t| component[*t as usize] as usize != c)
            {
                guards_of[c].push(g as u32);
            }
        }
        // A component waits on a guard if one of its edges inside it is in a
        // branch of one of those guards.
        let waits: Vec<bool> = components
            .iter()
            .enumerate()
            .map(|(c, members)| {
                !guards_of[c].is_empty()
                    && members.iter().any(|m| {
                        graph.edges[*m as usize].iter().any(|(t, p)| {
                            component[*t as usize] as usize == c
                                && graph.path_has_guard(*p, &guards_of[c])
                        })
                    })
            })
            .collect();
        // Level: how many waiting components lie upstream of a component, on
        // the longest path. Components come dependencies first.
        let mut level = vec![0usize; components.len()];
        for (c, members) in components.iter().enumerate() {
            let mut l = 0;
            for m in members {
                for t in &plain[*m as usize] {
                    let d = component[*t as usize] as usize;
                    if d != c {
                        l = l.max(level[d] + usize::from(waits[d]));
                    }
                }
            }
            level[c] = l;
        }
        let mut seeded = vec![false; formulas.len()];
        for (c, members) in components.iter().enumerate() {
            if cyclic[c] {
                for m in members {
                    seeded[*m as usize] = true;
                }
            }
        }
        let seeds = |seeded: &[bool]| -> Vec<CellKey> {
            formulas
                .iter()
                .zip(seeded)
                .filter(|(_, s)| **s)
                .map(|(c, _)| (c.sheet, c.row, c.column))
                .collect()
        };
        self.evaluate_seeded(formulas, spills, seeds(&seeded));
        let top = (0..components.len()).filter(|c| waits[*c]).map(|c| level[c]).max();
        let Some(top) = top else {
            return;
        };
        for current in 0..=top {
            let mut changed = false;
            for c in 0..components.len() {
                if !waits[c] || level[c] != current {
                    continue;
                }
                let selected: HashMap<u32, Selected> = guards_of[c]
                    .iter()
                    .map(|g| (*g, self.select(&graph.guards[*g as usize], formulas)))
                    .collect();
                let members = &components[c];
                let active: Vec<Vec<u32>> = (0..formulas.len() as u32)
                    .map(|n| {
                        if component[n as usize] as usize != c {
                            return Vec::new();
                        }
                        graph.edges[n as usize]
                            .iter()
                            .filter(|(t, p)| {
                                component[*t as usize] as usize == c && graph.active(*p, &selected)
                            })
                            .map(|(t, _)| *t)
                            .collect()
                    })
                    .collect();
                let (_, parts) = self::components(&active, Some(members));
                for part in parts {
                    let on_cycle = part.len() > 1 || active[part[0] as usize].contains(&part[0]);
                    if !on_cycle {
                        for m in part {
                            seeded[m as usize] = false;
                            changed = true;
                        }
                    }
                }
            }
            if changed {
                let spills = self.current_dynamic_spills();
                self.evaluate_seeded(formulas, spills, seeds(&seeded));
            }
        }
        self.close_dynamic_cycles(formulas, &plain, &mut seeded, &seeds);
    }

    /// A loop the static graph cannot see, closed through a reference made at
    /// run time (INDIRECT, OFFSET), is found by the evaluator wherever the
    /// recursion happens to enter it. Then the references every such formula
    /// makes now are added as edges, the new components are seeded and the
    /// evaluation runs again, until a pass closes no loop.
    fn close_dynamic_cycles(
        &mut self,
        formulas: &[CellReferenceIndex],
        plain: &[Vec<u32>],
        seeded: &mut [bool],
        seeds: &dyn Fn(&[bool]) -> Vec<CellKey>,
    ) {
        let mut node_of: HashMap<CellKey, u32, KeyBuild> = HashMap::default();
        for (index, cell) in formulas.iter().enumerate() {
            node_of.insert((cell.sheet, cell.row, cell.column), index as u32);
        }
        let mut rounds = 0;
        while self.evaluation.cycles_closed > 0 && rounds < formulas.len() {
            rounds += 1;
            let mut edges: Vec<Vec<u32>> = plain.to_vec();
            let mut dynamic: Vec<Vec<u32>> = vec![Vec::new(); formulas.len()];
            for (n, &cell) in formulas.iter().enumerate() {
                let Some(f) = self.formula_index(cell) else {
                    continue;
                };
                let root = std::sync::Arc::clone(&self.parsed_formulas[cell.sheet as usize][f as usize].0);
                for node in runtime_references(&root) {
                    if let CalcResult::Range { left, right } =
                        self.evaluate_node_with_reference(node, cell)
                    {
                        // Spike: areas are expanded cell by cell, so very
                        // large ones are skipped.
                        let size = (left.row.abs_diff(right.row) as u64 + 1)
                            * (left.column.abs_diff(right.column) as u64 + 1);
                        if size > 100_000 {
                            continue;
                        }
                        let rows = (left.row.min(right.row))..=(left.row.max(right.row));
                        for row in rows {
                            for column in left.column.min(right.column)..=left.column.max(right.column) {
                                if let Some(t) = node_of.get(&(left.sheet, row, column)) {
                                    dynamic[n].push(*t);
                                }
                            }
                        }
                    }
                }
            }
            for (n, d) in dynamic.iter().enumerate() {
                edges[n].extend(d);
            }
            let (component, comps) = components(&edges, None);
            let mut grew = false;
            for (c, members) in comps.iter().enumerate() {
                let closes_dynamically = members.iter().any(|m| {
                    dynamic[*m as usize]
                        .iter()
                        .any(|t| component[*t as usize] as usize == c)
                });
                if closes_dynamically {
                    for m in members {
                        if !seeded[*m as usize] {
                            seeded[*m as usize] = true;
                            grew = true;
                        }
                    }
                }
            }
            if !grew {
                break;
            }
            let spills = self.current_dynamic_spills();
            self.evaluate_seeded(formulas, spills, seeds(seeded));
        }
    }

    /// The branch a guard selects, read from the sheet as it is now, the way
    /// IF and CHOOSE read their first argument.
    fn select(&mut self, guard: &Guard, formulas: &[CellReferenceIndex]) -> Selected {
        let cell = formulas[guard.owner as usize];
        match guard.kind {
            GuardKind::If => match self.evaluate_node_in_context(&guard.selector, cell) {
                CalcResult::Error { .. } => Selected::None,
                CalcResult::Range { .. } | CalcResult::Array(_) => Selected::All,
                other => match self.cast_to_bool(other, cell) {
                    Ok(true) => Selected::One(0),
                    Ok(false) => Selected::One(1),
                    Err(_) => Selected::None,
                },
            },
            GuardKind::Choose => match self.get_number_or_array(&guard.selector, cell) {
                Ok(NumberOrArray::Number(n)) => {
                    let n = n as usize;
                    if n >= 1 {
                        Selected::One(n as u32 - 1)
                    } else {
                        Selected::None
                    }
                }
                Ok(NumberOrArray::Array(_)) => Selected::All,
                Err(_) => Selected::None,
            },
            GuardKind::IfError { na_only } => {
                match self.evaluate_node_in_context(&guard.selector, cell) {
                    CalcResult::Range { .. } | CalcResult::Array(_) => Selected::All,
                    CalcResult::Error { error, .. } if !na_only || error == Error::NA => {
                        Selected::One(0)
                    }
                    _ => Selected::None,
                }
            }
        }
    }

    fn static_graph(&self, formulas: &[CellReferenceIndex]) -> Graph {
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
                // Spill cells are left out: where an array spills is only
                // known once it has run, and the cells of the last evaluation
                // are history. The evaluator's restart log decides an array
                // that reads its own spill area.
                let node = match &*cell {
                    Cell::CellFormula { .. } | Cell::ArrayFormula { .. } => {
                        node_of.get(&(sheet, row, column)).copied()
                    }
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
        let targets_of = |areas: &[(Area, u32)], out: &mut Vec<(u32, u32)>| {
            for &((sheet, row1, column1, row2, column2), path) in areas {
                if row1 > row2 || column1 > column2 {
                    continue;
                }
                let Some(columns) = index.get(&sheet) else {
                    continue;
                };
                for (_, rows) in columns.range(column1..=column2) {
                    out.extend(rows.range(row1..=row2).map(|(_, node)| (*node, path)));
                }
            }
        };
        let mut graph = Graph {
            edges: Vec::with_capacity(formulas.len()),
            paths: vec![(0, 0, 0)],
            guards: Vec::new(),
        };
        let mut areas = Vec::new();
        for (owner, &cell) in formulas.iter().enumerate() {
            areas.clear();
            let first_guard = graph.guards.len();
            if let Some(f) = self.formula_index(cell) {
                let node = &self.parsed_formulas[cell.sheet as usize][f as usize].0;
                self.collect_areas(node, cell, &mut areas, 0, Some((owner as u32, &mut graph)));
            }
            let mut targets = Vec::new();
            targets_of(&areas, &mut targets);
            targets.sort_unstable();
            targets.dedup();
            graph.edges.push(targets);
            for guard in &mut graph.guards[first_guard..] {
                let mut selector_areas = Vec::new();
                self.collect_areas(&guard.selector, cell, &mut selector_areas, 0, None);
                let mut t = Vec::new();
                targets_of(&selector_areas, &mut t);
                guard.targets = t.into_iter().map(|(n, _)| n).collect();
                guard.targets.sort_unstable();
                guard.targets.dedup();
            }
        }
        graph
    }

    fn formula_index(&self, cell: CellReferenceIndex) -> Option<i32> {
        match self.fetch_cell(cell).as_deref() {
            Some(Cell::CellFormula { f, .. }) | Some(Cell::ArrayFormula { f, .. }) => Some(*f),
            _ => None,
        }
    }

    /// Every area the formula names, as it would be read from `cell`, with
    /// the branches it sits in. Without a graph, guards are not recorded and
    /// every area is on path 0.
    fn collect_areas(
        &self,
        root: &Node,
        cell: CellReferenceIndex,
        out: &mut Vec<(Area, u32)>,
        depth: usize,
        mut graph: Option<(u32, &mut Graph)>,
    ) {
        let mut work: Vec<(&Node, u32)> = vec![(root, 0)];
        while let Some((node, path)) = work.pop() {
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
                    out.push(((*sheet_index, row, column, row, column), path));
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
                    out.push(((*sheet_index, r1.min(r2), c1.min(c2), r1.max(r2), c1.max(c2)), path));
                }
                Node::FunctionKind { kind, args } => {
                    let guard_kind = match kind {
                        Function::If if args.len() == 2 || args.len() == 3 => Some(GuardKind::If),
                        Function::Choose if args.len() >= 2 => Some(GuardKind::Choose),
                        Function::Iferror if args.len() == 2 => {
                            Some(GuardKind::IfError { na_only: false })
                        }
                        Function::Ifna if args.len() == 2 => Some(GuardKind::IfError { na_only: true }),
                        _ => None,
                    };
                    if let Some(guard_kind) = guard_kind {
                        let literal = match (&args[0], guard_kind) {
                            (Node::BooleanKind(b), GuardKind::If) => Some(if *b { 0 } else { 1 }),
                            (Node::NumberKind(n), GuardKind::If) => {
                                Some(if *n != 0.0 { 0 } else { 1 })
                            }
                            (Node::NumberKind(n), GuardKind::Choose) => {
                                let n = *n as usize;
                                Some(if n >= 1 { n as u32 - 1 } else { u32::MAX })
                            }
                            (
                                Node::NumberKind(_) | Node::BooleanKind(_) | Node::StringKind(_),
                                GuardKind::IfError { .. },
                            ) => Some(u32::MAX),
                            _ => None,
                        };
                        let branches = &args[1..];
                        if let Some(selected) = literal {
                            if guard_kind != GuardKind::If && guard_kind != GuardKind::Choose {
                                work.push((&args[0], path));
                            }
                            if let Some(branch) = branches.get(selected as usize) {
                                work.push((branch, path));
                            }
                            continue;
                        }
                        work.push((&args[0], path));
                        match graph.as_mut() {
                            Some((owner, graph)) => {
                                let g = graph.guards.len() as u32;
                                graph.guards.push(Guard {
                                    kind: guard_kind,
                                    owner: *owner,
                                    selector: args[0].clone(),
                                    targets: Vec::new(),
                                    pure: is_pure(&args[0]),
                                });
                                for (b, branch) in branches.iter().enumerate() {
                                    graph.paths.push((path, g, b as u32));
                                    work.push((branch, graph.paths.len() as u32 - 1));
                                }
                            }
                            None => work.extend(branches.iter().map(|b| (b, path))),
                        }
                        continue;
                    }
                    // CELL looks at the value only for "contents" (and when
                    // the info type is not a literal).
                    let cell_info_only = matches!(kind, Function::Cell)
                        && matches!(args.first(), Some(Node::StringKind(info))
                            if !info.eq_ignore_ascii_case("contents"));
                    let skip_references = cell_info_only
                        || matches!(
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
                        if reference_only && static_area(arg, cell).is_some() {
                            continue;
                        }
                        // TYPE of a range of more than one cell is 64 without
                        // looking at it.
                        if matches!(kind, Function::Type) {
                            if let Some((_, r1, c1, r2, c2)) = static_area(arg, cell) {
                                if (r1, c1) != (r2, c2) {
                                    continue;
                                }
                            }
                        }
                        work.push((arg, path));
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
                            out.push(((r.sheet, r.row, r.column, r.row, r.column), path));
                        }
                        Some(ParsedDefinedName::RangeReference(range)) => {
                            let (l, r) = (range.left, range.right);
                            let area = (
                                l.sheet,
                                l.row.min(r.row),
                                l.column.min(r.column),
                                l.row.max(r.row),
                                l.column.max(r.column),
                            );
                            out.push((area, path));
                        }
                        Some(ParsedDefinedName::Formula(formula)) => {
                            let mut inner = Vec::new();
                            self.collect_areas(formula, cell, &mut inner, depth + 1, None);
                            out.extend(inner.into_iter().map(|(a, _)| (a, path)));
                        }
                        _ => {}
                    }
                }
                Node::OpIntersectKind { left, right }
                    if static_area(left, cell).is_some() && static_area(right, cell).is_some() =>
                {
                    if let Some(area) = static_area(node, cell) {
                        out.push((area, path));
                    }
                }
                Node::OpRangeKind { left, right }
                | Node::OpIntersectKind { left, right }
                | Node::OpConcatenateKind { left, right }
                | Node::OpSumKind { left, right, .. }
                | Node::OpProductKind { left, right, .. }
                | Node::OpPowerKind { left, right }
                | Node::CompareKind { left, right, .. } => {
                    work.push((right, path));
                    work.push((left, path));
                }
                Node::OpUnionKind(nodes) => work.extend(nodes.iter().map(|n| (n, path))),
                Node::LambdaDefKind { body, .. } => work.push((body, path)),
                Node::LambdaCallKind { lambda, args } => {
                    work.push((lambda, path));
                    work.extend(args.iter().map(|n| (n, path)));
                }
                Node::NamedFunctionKind { args, .. } => {
                    work.extend(args.iter().map(|n| (n, path)))
                }
                Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
                    work.push((child, path))
                }
                Node::UnaryKind { right, .. } => work.push((right, path)),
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

impl Graph {
    fn path_has_guard(&self, mut path: u32, guards: &[u32]) -> bool {
        while path != 0 {
            let (parent, g, _) = self.paths[path as usize];
            if guards.contains(&g) {
                return true;
            }
            path = parent;
        }
        false
    }

    /// Whether every guard of the path that was read selects its branch.
    fn active(&self, mut path: u32, selected: &HashMap<u32, Selected>) -> bool {
        while path != 0 {
            let (parent, g, branch) = self.paths[path as usize];
            match selected.get(&g) {
                Some(Selected::One(b)) if *b != branch => return false,
                Some(Selected::None) => return false,
                _ => {}
            }
            path = parent;
        }
        true
    }
}

/// The area a reference names when it can be told from the formula alone:
/// a cell, a range or an intersection of those. An empty intersection is
/// still a reference (#NULL!), with no area: it reads nothing.
fn static_area(node: &Node, cell: CellReferenceIndex) -> Option<Area> {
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
            Some((*sheet_index, row, column, row, column))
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
            Some((*sheet_index, r1.min(r2), c1.min(c2), r1.max(r2), c1.max(c2)))
        }
        Node::OpIntersectKind { left, right } => {
            let (s1, a1, b1, a2, b2) = static_area(left, cell)?;
            let (s2, c1, d1, c2, d2) = static_area(right, cell)?;
            let area = (s1, a1.max(c1), b1.max(d1), a2.min(c2), b2.min(d2));
            if s1 != s2 || area.1 > area.3 || area.2 > area.4 {
                // Nothing in common: read as an area outside the sheet.
                return Some((s1, 0, 0, -1, -1));
            }
            Some(area)
        }
        _ => None,
    }
}

/// Calls nothing volatile, nothing that makes a reference at run time, and
/// no name, so what it reads is what its references name.
/// The INDIRECT and OFFSET calls of a formula, outermost first.
fn runtime_references(root: &Node) -> Vec<&Node> {
    let mut found = Vec::new();
    let mut work = vec![root];
    while let Some(node) = work.pop() {
        match node {
            Node::FunctionKind { kind, args } => {
                if matches!(kind, Function::Indirect | Function::Offset) {
                    found.push(node);
                }
                work.extend(args.iter());
            }
            Node::OpRangeKind { left, right }
            | Node::OpIntersectKind { left, right }
            | Node::OpConcatenateKind { left, right }
            | Node::OpSumKind { left, right, .. }
            | Node::OpProductKind { left, right, .. }
            | Node::OpPowerKind { left, right }
            | Node::CompareKind { left, right, .. } => {
                work.push(left);
                work.push(right);
            }
            Node::OpUnionKind(nodes) => work.extend(nodes.iter()),
            Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
                work.push(child)
            }
            Node::UnaryKind { right, .. } => work.push(right),
            Node::LambdaCallKind { args, .. } | Node::NamedFunctionKind { args, .. } => {
                work.extend(args.iter())
            }
            _ => {}
        }
    }
    found
}

fn is_pure(root: &Node) -> bool {
    let mut work = vec![root];
    while let Some(node) = work.pop() {
        match node {
            Node::FunctionKind { kind, args } => {
                if matches!(
                    kind,
                    Function::Rand
                        | Function::Randbetween
                        | Function::Randarray
                        | Function::Indirect
                        | Function::Offset
                ) {
                    return false;
                }
                work.extend(args.iter());
            }
            Node::DefinedNameKind { .. }
            | Node::NamedFunctionKind { .. }
            | Node::LambdaCallKind { .. }
            | Node::LambdaDefKind { .. }
            | Node::OpRangeKind { .. }
            | Node::TableNameKind(_) => return false,
            Node::OpIntersectKind { left, right }
            | Node::OpConcatenateKind { left, right }
            | Node::OpSumKind { left, right, .. }
            | Node::OpProductKind { left, right, .. }
            | Node::OpPowerKind { left, right }
            | Node::CompareKind { left, right, .. } => {
                work.push(left);
                work.push(right);
            }
            Node::OpUnionKind(nodes) => work.extend(nodes.iter()),
            Node::ImplicitIntersection { child, .. } | Node::SpillRangeOperator { child } => {
                work.push(child)
            }
            Node::UnaryKind { right, .. } => work.push(right),
            _ => {}
        }
    }
    true
}

/// Strongly connected components, by Tarjan's algorithm with an explicit
/// stack so that a long chain does not use the stack of the thread. Only
/// `only` is visited when given. Returns the component of every node and the
/// components, each one after every component it has an edge to.
fn components(edges: &[Vec<u32>], only: Option<&[u32]>) -> (Vec<u32>, Vec<Vec<u32>>) {
    const UNSEEN: u32 = u32::MAX;
    let n = edges.len();
    let mut order = vec![UNSEEN; n];
    let mut low = vec![0u32; n];
    let mut on_stack = vec![false; n];
    let mut stack: Vec<u32> = Vec::new();
    let mut component = vec![UNSEEN; n];
    let mut out: Vec<Vec<u32>> = Vec::new();
    let mut next = 0u32;
    let mut calls: Vec<(u32, usize)> = Vec::new();
    let all: Vec<u32>;
    let starts: &[u32] = match only {
        Some(s) => s,
        None => {
            all = (0..n as u32).collect();
            &all
        }
    };
    for &start in starts {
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
                if order[wu] == UNSEEN {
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
                let id = out.len() as u32;
                let mut members = Vec::new();
                loop {
                    let w = stack.pop().expect("Tarjan stack");
                    on_stack[w as usize] = false;
                    component[w as usize] = id;
                    members.push(w);
                    if w == v {
                        break;
                    }
                }
                members.sort_unstable();
                out.push(members);
            }
        }
    }
    (component, out)
}
