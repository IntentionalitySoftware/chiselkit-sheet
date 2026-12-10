//! The dependency graph of a workbook's formulas, kept across transactions.
//!
//! Every formula cell is a node with the cells and ranges its parsed formula
//! reads. Edges are kept in reverse, from a position to the formulas that
//! read it, so that the cells a change reaches (its *cone*) are found without
//! looking at any other formula. A dynamic array adds two kinds of edge: the
//! cells of its spill area are written by the anchor, so their readers depend
//! on the anchor; and the anchor depends on every cell of the area it covers
//! or wanted to cover, since putting something there blocks it.

use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};

use engine_base::chisel::{Area, FormulaDeps};

/// `(sheet index, row, column)`.
pub(crate) type Key = (u32, i32, i32);

const LAST_ROW: i32 = 1_048_576;
const LAST_COLUMN: i32 = 16_384;
/// Rectangles of at most this many cells are indexed cell by cell.
const SMALL_AREA: i64 = 16;

/// Rectangles, each with an owner, found by the positions they contain. A
/// rectangle is indexed cell by cell when small, and otherwise along its
/// shorter side, one entry per row or per column: a whole-column range costs
/// one entry, a full sheet 16,384.
/// `(first, last, owner)`: the span of a rectangle along one row or column.
type Spans = Vec<(i32, i32, Key)>;

#[derive(Default)]
struct RectIndex {
    cells: HashMap<Key, Vec<Key>>,
    rows: HashMap<(u32, i32), Spans>,
    columns: HashMap<(u32, i32), Spans>,
}

fn clip(area: Area) -> Option<Area> {
    let (sheet, r1, c1, r2, c2) = area;
    let (r1, c1, r2, c2) = (r1.max(1), c1.max(1), r2.min(LAST_ROW), c2.min(LAST_COLUMN));
    (r1 <= r2 && c1 <= c2).then_some((sheet, r1, c1, r2, c2))
}

impl RectIndex {
    fn insert(&mut self, area: Area, owner: Key) {
        let Some((sheet, r1, c1, r2, c2)) = clip(area) else {
            return;
        };
        let (height, width) = ((r2 - r1 + 1) as i64, (c2 - c1 + 1) as i64);
        if height * width <= SMALL_AREA {
            for row in r1..=r2 {
                for column in c1..=c2 {
                    self.cells
                        .entry((sheet, row, column))
                        .or_default()
                        .push(owner);
                }
            }
        } else if height <= width {
            for row in r1..=r2 {
                self.rows
                    .entry((sheet, row))
                    .or_default()
                    .push((c1, c2, owner));
            }
        } else {
            for column in c1..=c2 {
                self.columns
                    .entry((sheet, column))
                    .or_default()
                    .push((r1, r2, owner));
            }
        }
    }

    fn remove(&mut self, area: Area, owner: Key) {
        fn take<K: std::hash::Hash + Eq, T: PartialEq>(
            map: &mut HashMap<K, Vec<T>>,
            key: K,
            item: &T,
        ) {
            if let Some(list) = map.get_mut(&key) {
                if let Some(i) = list.iter().position(|x| x == item) {
                    list.remove(i);
                }
                if list.is_empty() {
                    map.remove(&key);
                }
            }
        }
        let Some((sheet, r1, c1, r2, c2)) = clip(area) else {
            return;
        };
        let (height, width) = ((r2 - r1 + 1) as i64, (c2 - c1 + 1) as i64);
        if height * width <= SMALL_AREA {
            for row in r1..=r2 {
                for column in c1..=c2 {
                    take(&mut self.cells, (sheet, row, column), &owner);
                }
            }
        } else if height <= width {
            for row in r1..=r2 {
                take(&mut self.rows, (sheet, row), &(c1, c2, owner));
            }
        } else {
            for column in c1..=c2 {
                take(&mut self.columns, (sheet, column), &(r1, r2, owner));
            }
        }
    }

    fn query(&self, (sheet, row, column): Key, out: &mut Vec<Key>) {
        if let Some(owners) = self.cells.get(&(sheet, row, column)) {
            out.extend_from_slice(owners);
        }
        if let Some(entries) = self.rows.get(&(sheet, row)) {
            out.extend(
                entries
                    .iter()
                    .filter(|e| e.0 <= column && column <= e.1)
                    .map(|e| e.2),
            );
        }
        if let Some(entries) = self.columns.get(&(sheet, column)) {
            out.extend(
                entries
                    .iter()
                    .filter(|e| e.0 <= row && row <= e.1)
                    .map(|e| e.2),
            );
        }
    }
}

/// What a dynamic anchor covers after its last evaluation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Footprint {
    /// `(width, height)`: the area spilled over or, if blocked, wanted.
    pub(crate) area: (i32, i32),
    /// `#SPILL!` because a cell of the area is occupied.
    pub(crate) blocked: bool,
}

impl Footprint {
    fn rect(&self, (sheet, row, column): Key) -> Area {
        (
            sheet,
            row,
            column,
            row + self.area.1 - 1,
            column + self.area.0 - 1,
        )
    }

    /// The cells the anchor writes besides its own.
    pub(crate) fn spilled(&self, anchor: Key) -> Vec<Key> {
        if self.blocked {
            return Vec::new();
        }
        let (sheet, row, column) = anchor;
        let mut cells = Vec::new();
        for r in row..row + self.area.1 {
            for c in column..column + self.area.0 {
                if (r, c) != (row, column) {
                    cells.push((sheet, r, c));
                }
            }
        }
        cells
    }
}

/// The cells a change reaches, in the order to evaluate them.
pub(crate) struct Cone {
    /// Formula cells, every one after what it reads (cycles excepted).
    pub(crate) order: Vec<Key>,
}

#[derive(Default)]
pub(crate) struct Graph {
    formulas: HashMap<Key, FormulaDeps>,
    readers: HashMap<Key, Vec<Key>>,
    ranges: RectIndex,
    footprints: HashMap<Key, Footprint>,
    covers: RectIndex,
    /// Formulas by what makes them change without an edit.
    pub(crate) clock: BTreeSet<Key>,
    pub(crate) random: BTreeSet<Key>,
    pub(crate) dynamic: BTreeSet<Key>,
    pub(crate) sheets: BTreeSet<Key>,
    pub(crate) anchors: BTreeSet<Key>,
}

impl Graph {
    pub(crate) fn is_formula(&self, key: &Key) -> bool {
        self.formulas.contains_key(key)
    }

    pub(crate) fn formulas(&self) -> impl Iterator<Item = &Key> {
        self.formulas.keys()
    }

    /// Replaces what is known about the cell: `deps` for a formula, `None`
    /// for anything else.
    pub(crate) fn set(&mut self, key: Key, deps: Option<FormulaDeps>) {
        if let Some(old) = self.formulas.remove(&key) {
            for cell in &old.cells {
                if let Some(list) = self.readers.get_mut(cell) {
                    if let Some(i) = list.iter().position(|k| *k == key) {
                        list.remove(i);
                    }
                    if list.is_empty() {
                        self.readers.remove(cell);
                    }
                }
            }
            for range in &old.ranges {
                self.ranges.remove(*range, key);
            }
            for set in [
                &mut self.clock,
                &mut self.random,
                &mut self.dynamic,
                &mut self.sheets,
                &mut self.anchors,
            ] {
                set.remove(&key);
            }
        }
        let Some(deps) = deps else {
            return;
        };
        for cell in &deps.cells {
            self.readers.entry(*cell).or_default().push(key);
        }
        for range in &deps.ranges {
            self.ranges.insert(*range, key);
        }
        for (flag, set) in [
            (deps.clock, &mut self.clock),
            (deps.random, &mut self.random),
            (deps.dynamic, &mut self.dynamic),
            (deps.sheets, &mut self.sheets),
            (deps.anchor, &mut self.anchors),
        ] {
            if flag {
                set.insert(key);
            }
        }
        self.formulas.insert(key, deps);
    }

    pub(crate) fn footprint(&self, anchor: &Key) -> Option<Footprint> {
        self.footprints.get(anchor).copied()
    }

    pub(crate) fn footprints(&self) -> impl Iterator<Item = (&Key, &Footprint)> {
        self.footprints.iter()
    }

    pub(crate) fn set_footprint(&mut self, anchor: Key, footprint: Option<Footprint>) {
        if let Some(old) = self.footprints.remove(&anchor) {
            self.covers.remove(old.rect(anchor), anchor);
        }
        if let Some(new) = footprint {
            self.covers.insert(new.rect(anchor), anchor);
            self.footprints.insert(anchor, new);
        }
    }

    /// The anchors whose area (spilled or wanted) contains `cell`.
    pub(crate) fn covering(&self, cell: Key) -> Vec<Key> {
        let mut out = Vec::new();
        self.covers.query(cell, &mut out);
        out
    }

    /// Formulas that depend on what is at `cell`.
    fn users(&self, cell: Key, out: &mut Vec<Key>) {
        if let Some(list) = self.readers.get(&cell) {
            out.extend_from_slice(list);
        }
        self.ranges.query(cell, out);
        self.covers.query(cell, out);
    }

    /// The formulas reached from the changed positions `changed` and the
    /// formulas `forced`, ordered for evaluation: strongly connected
    /// components in dependency order, each in natural order.
    pub(crate) fn cone(&self, changed: &BTreeSet<Key>, forced: &BTreeSet<Key>) -> Cone {
        let mut members: HashSet<Key> = HashSet::new();
        let mut order_found: Vec<Key> = Vec::new();
        let mut edges: HashMap<Key, Vec<Key>> = HashMap::new();
        let mut queue: VecDeque<Key> = VecDeque::new();
        let mut users = Vec::new();
        let mut admit = |key: Key, members: &mut HashSet<Key>, queue: &mut VecDeque<Key>| {
            if members.insert(key) {
                order_found.push(key);
                queue.push_back(key);
            }
        };
        for key in forced {
            admit(*key, &mut members, &mut queue);
        }
        // A changed position that is not a formula is a source: what reads it,
        // or what its old spill covered, is reached through it.
        let mut sources: VecDeque<Key> = VecDeque::new();
        for key in changed {
            if self.is_formula(key) {
                admit(*key, &mut members, &mut queue);
            } else {
                sources.push_back(*key);
            }
        }
        loop {
            let (from, is_member) = if let Some(k) = sources.pop_front() {
                (k, false)
            } else if let Some(k) = queue.pop_front() {
                (k, true)
            } else {
                break;
            };
            let mut positions = vec![from];
            if let Some(footprint) = self.footprints.get(&from) {
                positions.extend(footprint.spilled(from));
            }
            for position in positions {
                users.clear();
                self.users(position, &mut users);
                for &user in &users {
                    if user == from {
                        continue;
                    }
                    if is_member {
                        edges.entry(from).or_default().push(user);
                    }
                    admit(user, &mut members, &mut queue);
                }
            }
        }
        for list in edges.values_mut() {
            list.sort_unstable();
            list.dedup();
        }
        let mut nodes = order_found;
        nodes.sort_unstable();
        Cone {
            order: topological(&nodes, &edges),
        }
    }
}

/// Tarjan's strongly connected components, iteratively, emitted so that a
/// component comes after every component it is reached from. Within one
/// component the cells keep their natural order.
fn topological(nodes: &[Key], edges: &HashMap<Key, Vec<Key>>) -> Vec<Key> {
    const NONE: usize = usize::MAX;
    let index_of: HashMap<Key, usize> = nodes.iter().enumerate().map(|(i, k)| (*k, i)).collect();
    let n = nodes.len();
    let succ: Vec<Vec<usize>> = nodes
        .iter()
        .map(|k| {
            edges
                .get(k)
                .map(|list| {
                    list.iter()
                        .filter_map(|u| index_of.get(u).copied())
                        .collect()
                })
                .unwrap_or_default()
        })
        .collect();
    let mut index = vec![NONE; n];
    let mut low = vec![0usize; n];
    let mut on_stack = vec![false; n];
    let mut stack: Vec<usize> = Vec::new();
    let mut components: Vec<Vec<usize>> = Vec::new();
    let mut next = 0usize;
    let mut calls: Vec<(usize, usize)> = Vec::new();
    for root in 0..n {
        if index[root] != NONE {
            continue;
        }
        calls.push((root, 0));
        index[root] = next;
        low[root] = next;
        next += 1;
        stack.push(root);
        on_stack[root] = true;
        while let Some(&mut (v, ref mut child)) = calls.last_mut() {
            if *child < succ[v].len() {
                let w = succ[v][*child];
                *child += 1;
                if index[w] == NONE {
                    index[w] = next;
                    low[w] = next;
                    next += 1;
                    stack.push(w);
                    on_stack[w] = true;
                    calls.push((w, 0));
                } else if on_stack[w] {
                    low[v] = low[v].min(index[w]);
                }
            } else {
                calls.pop();
                if let Some(&(parent, _)) = calls.last() {
                    low[parent] = low[parent].min(low[v]);
                }
                if low[v] == index[v] {
                    let mut component = Vec::new();
                    loop {
                        let w = stack.pop().expect("Tarjan stack");
                        on_stack[w] = false;
                        component.push(w);
                        if w == v {
                            break;
                        }
                    }
                    component.sort_unstable();
                    components.push(component);
                }
            }
        }
    }
    // Tarjan emits a component after every component it reaches.
    components
        .into_iter()
        .rev()
        .flatten()
        .map(|i| nodes[i])
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn order_follows_edges_and_keeps_cycles_together() {
        let k = |r| (0u32, r, 1);
        let nodes = [k(1), k(2), k(3), k(4)];
        let mut edges = HashMap::new();
        edges.insert(k(4), vec![k(1)]);
        edges.insert(k(1), vec![k(2)]);
        edges.insert(k(2), vec![k(1), k(3)]);
        assert_eq!(topological(&nodes, &edges), vec![k(4), k(1), k(2), k(3)]);
    }

    #[test]
    fn rect_index_finds_large_and_small_areas() {
        let mut index = RectIndex::default();
        index.insert((0, 1, 1, LAST_ROW, 1), (0, 1, 2));
        index.insert((0, 2, 2, 3, 3), (0, 1, 3));
        index.insert((0, 5, 1, 5, 100), (0, 1, 4));
        fn found_in(index: &RectIndex, p: Key) -> Vec<Key> {
            let mut out = Vec::new();
            index.query(p, &mut out);
            out
        }
        assert_eq!(found_in(&index, (0, 9, 1)), vec![(0, 1, 2)]);
        assert_eq!(found_in(&index, (0, 5, 1)), vec![(0, 1, 4), (0, 1, 2)]);
        assert_eq!(found_in(&index, (0, 3, 3)), vec![(0, 1, 3)]);
        index.remove((0, 1, 1, LAST_ROW, 1), (0, 1, 2));
        assert_eq!(found_in(&index, (0, 9, 1)), Vec::<Key>::new());
    }
}
