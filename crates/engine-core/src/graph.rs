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

/// What a dynamic anchor did with its area at its last evaluation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Spill {
    /// Spilled over the area.
    Spilled,
    /// `#SPILL!`: something is in the area it wanted.
    Blocked,
    /// `#CIRC!`: what it wanted to spill over was read by its own inputs, or
    /// by anchors its inputs read.
    Circular,
}

/// What a dynamic anchor covers after its last evaluation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Footprint {
    /// `(width, height)`: the area spilled over or, if it could not spill,
    /// wanted.
    pub(crate) area: (i32, i32),
    pub(crate) spill: Spill,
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

    /// The cells of the area besides the anchor's own.
    pub(crate) fn area_cells(&self, anchor: Key) -> Vec<Key> {
        let (sheet, row, column) = anchor;
        let mut cells = Vec::new();
        for r in row..row.saturating_add(self.area.1).min(LAST_ROW + 1) {
            for c in column..column.saturating_add(self.area.0).min(LAST_COLUMN + 1) {
                if (r, c) != (row, column) {
                    cells.push((sheet, r, c));
                }
            }
        }
        cells
    }

    /// The cells the anchor writes besides its own.
    pub(crate) fn spilled(&self, anchor: Key) -> Vec<Key> {
        if self.spill != Spill::Spilled {
            return Vec::new();
        }
        self.area_cells(anchor)
    }
}

/// The cells a change reaches, and how to evaluate them.
#[derive(Default)]
pub(crate) struct Plan {
    /// Every formula reached.
    pub(crate) members: Vec<Key>,
    /// The dynamic anchors among them.
    pub(crate) anchors: Vec<Key>,
    /// The other formulas not expected on a cycle or downstream of one, every
    /// one after what it reads.
    pub(crate) ordered: Vec<Key>,
    /// The other formulas, in natural order.
    pub(crate) natural: Vec<Key>,
}

#[derive(Default)]
pub(crate) struct Graph {
    formulas: HashMap<Key, FormulaDeps>,
    readers: HashMap<Key, Vec<Key>>,
    ranges: RectIndex,
    /// The formula cells and anchors each formula read when it last ran,
    /// for formulas that ran since they were written.
    reads: HashMap<Key, Vec<Key>>,
    /// The areas each formula resolved dynamically when it last ran (also
    /// indexed in `ranges`).
    resolved: HashMap<Key, Vec<Area>>,
    footprints: HashMap<Key, Footprint>,
    covers: RectIndex,
    /// Formulas by what makes them change without an edit.
    pub(crate) clock: BTreeSet<Key>,
    pub(crate) random: BTreeSet<Key>,
    pub(crate) sheets: BTreeSet<Key>,
    pub(crate) anchors: BTreeSet<Key>,
    /// Anchors whose footprint is circular.
    circular: BTreeSet<Key>,
    /// Circular anchors with something in their area: `evaluate()` would
    /// find them blocked, so the next evaluation runs them.
    pub(crate) unsettled: BTreeSet<Key>,
    /// Set when an anchor appeared or went away.
    anchors_changed: bool,
    /// Formulas whose value is `#CIRC!`.
    circ: HashSet<Key>,
    /// `(reader, was an anchor, formula)`: a formula rewritten or cleared
    /// since the last plan had read a `#CIRC!` formula when it last ran.
    left_cycles: Vec<(Key, bool, Key)>,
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
        let was_anchor = self.anchors.contains(&key);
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
                &mut self.sheets,
                &mut self.anchors,
            ] {
                set.remove(&key);
            }
        }
        self.forget_reads(key, was_anchor);
        let is_anchor = deps.as_ref().is_some_and(|d| d.anchor);
        if was_anchor != is_anchor {
            self.anchors_changed = true;
        }
        let Some(deps) = deps else {
            self.circ.remove(&key);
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
            (deps.sheets, &mut self.sheets),
            (deps.anchor, &mut self.anchors),
        ] {
            if flag {
                set.insert(key);
            }
        }
        self.formulas.insert(key, deps);
    }

    fn forget_reads(&mut self, key: Key, anchor: bool) {
        if let Some(old) = self.reads.remove(&key) {
            for target in old {
                if self.formulas.contains_key(&target) {
                    self.left_cycles.push((key, anchor, target));
                }
            }
        }
        if let Some(old) = self.resolved.remove(&key) {
            for area in old {
                self.ranges.remove(area, key);
            }
        }
    }

    /// Records what the formula at `key` read when it last ran: the formula
    /// cells and anchors, and the areas it resolved dynamically.
    pub(crate) fn set_reads(&mut self, key: Key, mut formulas: Vec<Key>, resolved: Vec<Area>) {
        if !self.formulas.contains_key(&key) {
            return;
        }
        self.reads.remove(&key);
        self.forget_reads(key, false);
        formulas.sort_unstable();
        formulas.dedup();
        self.reads.insert(key, formulas);
        if !resolved.is_empty() {
            let mut resolved = resolved;
            resolved.sort_unstable();
            resolved.dedup();
            for area in &resolved {
                self.ranges.insert(*area, key);
            }
            self.resolved.insert(key, resolved);
        }
    }

    /// Forgets the rewritten readers of `#CIRC!` formulas: a plan took them.
    pub(crate) fn clear_left_cycles(&mut self) {
        self.left_cycles.clear();
    }

    /// Records whether the formula at `key` evaluated to `#CIRC!`.
    pub(crate) fn set_circular_value(&mut self, key: Key, circular: bool) {
        if circular && self.formulas.contains_key(&key) {
            self.circ.insert(key);
        } else {
            self.circ.remove(&key);
        }
    }

    /// The `#CIRC!` formulas reached from `start` through what they read,
    /// `start` included: where a formula reading `start` enters the cycle.
    fn cycle_region(&self, start: Key) -> Vec<Key> {
        let mut seen: HashSet<Key> = HashSet::from([start]);
        let mut todo = vec![start];
        while let Some(key) = todo.pop() {
            for target in self.reads.get(&key).into_iter().flatten() {
                if self.circ.contains(target) && seen.insert(*target) {
                    todo.push(*target);
                }
            }
        }
        let mut region: Vec<Key> = seen.into_iter().collect();
        region.sort_unstable();
        region
    }

    /// The formulas that read a `#CIRC!` formula, directly or through
    /// others: the only ones through which a run can enter a cycle.
    fn tainted(&self) -> HashSet<Key> {
        let mut tainted: HashSet<Key> = self.circ.iter().copied().collect();
        let mut todo: Vec<Key> = self.circ.iter().copied().collect();
        let mut users = Vec::new();
        while let Some(key) = todo.pop() {
            let mut positions = vec![key];
            if let Some(footprint) = self.footprints.get(&key) {
                positions.extend(footprint.spilled(key));
            }
            for position in positions {
                users.clear();
                self.users(position, &mut users);
                for &user in &users {
                    if tainted.insert(user) {
                        todo.push(user);
                    }
                }
            }
        }
        tainted
    }

    /// The formulas among `tainted` that `key` is expected to read: what it
    /// read last time, or what it names if it has not run since it was
    /// written.
    fn expected_reads(&self, key: &Key, tainted: &HashSet<Key>) -> Vec<Key> {
        if let Some(read) = self.reads.get(key) {
            return read
                .iter()
                .filter(|k| tainted.contains(k))
                .copied()
                .collect();
        }
        let Some(deps) = self.formulas.get(key) else {
            return Vec::new();
        };
        let mut found: Vec<Key> = deps
            .cells
            .iter()
            .filter(|k| tainted.contains(k))
            .copied()
            .collect();
        for &(sheet, r1, c1, r2, c2) in &deps.ranges {
            found.extend(tainted.iter().filter(|&&(s, r, c)| {
                s == sheet && (r1..=r2).contains(&r) && (c1..=c2).contains(&c)
            }));
        }
        found
    }

    /// The `#CIRC!` formulas outside `members` that running `start` reaches,
    /// directly or through formulas outside `members` that it runs on the
    /// way (`start` included).
    fn circular_targets(
        &self,
        start: &[Key],
        members: &HashSet<Key>,
        tainted: &HashSet<Key>,
    ) -> Vec<Key> {
        let mut found = Vec::new();
        let mut seen: HashSet<Key> = start.iter().copied().collect();
        let mut todo: Vec<(Key, bool)> = start.iter().map(|k| (*k, true)).collect();
        while let Some((at, first)) = todo.pop() {
            if !first || !members.contains(&at) {
                if self.circ.contains(&at) {
                    found.push(at);
                    continue;
                }
                if !first && !tainted.contains(&at) {
                    continue;
                }
            }
            for target in self.expected_reads(&at, tainted) {
                if !members.contains(&target) && seen.insert(target) {
                    todo.push((target, false));
                }
            }
        }
        found
    }

    /// Whether `evaluate()` may reach `from` before `bound`: `from` or a
    /// formula that reads it, directly or through others, comes first in
    /// natural order or is an anchor, which runs before every other formula.
    fn reached_before(&self, from: Key, bound: Key) -> bool {
        let mut seen: HashSet<Key> = HashSet::from([from]);
        let mut todo = vec![from];
        let mut users = Vec::new();
        while let Some(key) = todo.pop() {
            if key < bound || self.anchors.contains(&key) {
                return true;
            }
            let mut positions = vec![key];
            if let Some(footprint) = self.footprints.get(&key) {
                if footprint.spill == Spill::Spilled {
                    positions.extend(footprint.spilled(key));
                }
            }
            for position in positions {
                users.clear();
                self.users(position, &mut users);
                for &user in &users {
                    if self.expects(&user, &key) && seen.insert(user) {
                        todo.push(user);
                    }
                }
            }
        }
        false
    }

    /// Whether the anchors changed since the last call.
    pub(crate) fn take_anchors_changed(&mut self) -> bool {
        std::mem::take(&mut self.anchors_changed)
    }

    pub(crate) fn footprint(&self, anchor: &Key) -> Option<Footprint> {
        self.footprints.get(anchor).copied()
    }

    pub(crate) fn footprints(&self) -> impl Iterator<Item = (&Key, &Footprint)> {
        self.footprints.iter()
    }

    /// The circular anchors, with the area each wanted.
    pub(crate) fn circular_areas(&self) -> Vec<(Key, (i32, i32))> {
        self.circular
            .iter()
            .filter_map(|a| self.footprints.get(a).map(|f| (*a, f.area)))
            .collect()
    }

    pub(crate) fn circular(&self) -> impl Iterator<Item = &Key> {
        self.circular.iter()
    }

    pub(crate) fn set_footprint(&mut self, anchor: Key, footprint: Option<Footprint>) {
        if let Some(old) = self.footprints.remove(&anchor) {
            self.covers.remove(old.rect(anchor), anchor);
        }
        self.circular.remove(&anchor);
        if let Some(new) = footprint {
            self.covers.insert(new.rect(anchor), anchor);
            self.footprints.insert(anchor, new);
            if new.spill == Spill::Circular {
                self.circular.insert(anchor);
            }
        } else {
            self.unsettled.remove(&anchor);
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

    /// Whether `user` is expected to read the formula `from` when it runs:
    /// it read it last time, or one of them has not run since it was written
    /// (only reads of formulas are recorded, so a cell that was a constant
    /// when `user` last ran is not on record).
    fn expects(&self, user: &Key, from: &Key) -> bool {
        match (self.reads.get(user), self.reads.contains_key(from)) {
            (Some(read), true) => read.binary_search(from).is_ok(),
            _ => true,
        }
    }

    /// The formulas reached from the changed positions `changed` and the
    /// formulas `forced`, and how to evaluate them. Anchors run first; the
    /// others in dependency order, except those on a cycle or downstream of
    /// one, judged by what each formula read when it last ran, which run in
    /// natural order.
    ///
    /// A cycle's `#CIRC!` marks depend on where `evaluate()` enters it: the
    /// first formula, in its order, that reads into it. A reached formula
    /// that comes before every formula of a cycle region it reads, or an
    /// anchor (anchors run first), may be that entry now; a rewritten one may
    /// have been it. Either way the region is evaluated again.
    pub(crate) fn plan(&self, changed: &BTreeSet<Key>, forced: &BTreeSet<Key>) -> Plan {
        let mut members: HashSet<Key> = HashSet::new();
        let mut order_found: Vec<Key> = Vec::new();
        let mut edges: HashMap<Key, Vec<Key>> = HashMap::new();
        let mut looped: HashSet<Key> = HashSet::new();
        let mut queue: VecDeque<Key> = VecDeque::new();
        let mut users = Vec::new();
        let mut admit = |key: Key, members: &mut HashSet<Key>, queue: &mut VecDeque<Key>| {
            if members.insert(key) {
                order_found.push(key);
                queue.push_back(key);
            }
        };
        for key in forced {
            if self.is_formula(key) {
                admit(*key, &mut members, &mut queue);
            }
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
        let tainted = if self.circ.is_empty() {
            HashSet::new()
        } else {
            self.tainted()
        };
        for &(reader, anchor, target) in &self.left_cycles {
            if !tainted.contains(&target) {
                continue;
            }
            for target in self.circular_targets(&[target], &HashSet::new(), &tainted) {
                let region = self.cycle_region(target);
                if anchor
                    || region
                        .first()
                        .is_some_and(|first| self.reached_before(reader, *first))
                {
                    for key in region {
                        admit(key, &mut members, &mut queue);
                    }
                }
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
                match footprint.spill {
                    Spill::Spilled => positions.extend(footprint.spilled(from)),
                    // A circular anchor's area was read by its inputs or by
                    // anchors it reads: what reads there may change with it.
                    Spill::Circular => positions.extend(footprint.area_cells(from)),
                    Spill::Blocked => {}
                }
            }
            if is_member && !self.circ.is_empty() {
                for target in self.circular_targets(&[from], &members, &tainted) {
                    let region = self.cycle_region(target);
                    let entry = self.anchors.contains(&from)
                        || region
                            .first()
                            .is_some_and(|first| self.reached_before(from, *first));
                    if entry {
                        for key in region {
                            admit(key, &mut members, &mut queue);
                        }
                    }
                }
            }
            let ordering = is_member && !self.anchors.contains(&from);
            for position in positions {
                users.clear();
                self.users(position, &mut users);
                for &user in &users {
                    let edge =
                        ordering && !self.anchors.contains(&user) && self.expects(&user, &from);
                    if user == from {
                        if edge {
                            looped.insert(user);
                        }
                        continue;
                    }
                    if edge {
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
        let mut nodes: Vec<Key> = order_found
            .iter()
            .filter(|k| !self.anchors.contains(*k))
            .copied()
            .collect();
        nodes.sort_unstable();
        let components = components(&nodes, &edges);
        let mut cyclic: HashSet<Key> = HashSet::new();
        let mut todo: Vec<Key> = Vec::new();
        for component in &components {
            if component.len() > 1 || looped.contains(&component[0]) {
                for key in component {
                    if cyclic.insert(*key) {
                        todo.push(*key);
                    }
                }
            }
        }
        while let Some(key) = todo.pop() {
            for user in edges.get(&key).into_iter().flatten() {
                if cyclic.insert(*user) {
                    todo.push(*user);
                }
            }
        }
        let ordered: Vec<Key> = components
            .into_iter()
            .flatten()
            .filter(|k| !cyclic.contains(k))
            .collect();
        let mut natural: Vec<Key> = cyclic.into_iter().collect();
        natural.sort_unstable();
        let mut anchors: Vec<Key> = order_found
            .iter()
            .filter(|k| self.anchors.contains(*k))
            .copied()
            .collect();
        anchors.sort_unstable();
        Plan {
            members: order_found,
            anchors,
            ordered,
            natural,
        }
    }
}

/// Tarjan's strongly connected components, iteratively, in dependency order:
/// a component comes after every component it is reached from. Within one
/// component the cells keep their natural order.
fn components(nodes: &[Key], edges: &HashMap<Key, Vec<Key>>) -> Vec<Vec<Key>> {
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
        .map(|component| component.into_iter().map(|i| nodes[i]).collect())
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
        assert_eq!(
            components(&nodes, &edges),
            vec![vec![k(4)], vec![k(1), k(2)], vec![k(3)]]
        );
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
