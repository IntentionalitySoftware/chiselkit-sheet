//! Incremental recalculation (DAV-25, design §3; docs/contracts/m13.md §5).
//!
//! A cell write recalculates only the formulas it can reach, and reports the
//! same values, the same diff and so the same reply as a full pass, which
//! it falls back to whenever it cannot show that.
//!
//! * **The index** maps each cell to the formulas whose static mentions
//!   ([`static_mentions`]) contain it: single cells by position, ranges
//!   narrower than [`NARROW`] columns as row spans per column, wider ones in a
//!   list. A formula whose mentions are dynamic or unbounded (INDIRECT,
//!   OFFSET, computed range ends, names that do either), or that calls a
//!   volatile or position-dependent function, is **always dirty**. Nothing is
//!   learned from a previous run.
//! * **The cone** of an edit is the edited cells, every formula that mentions
//!   one of them or a formula of the cone, and every always-dirty formula,
//!   closed transitively; a dynamic or CSE anchor of the cone adds its area,
//!   whose readers mention its cells. A formula outside the cone reads only
//!   cells whose values do not change, so its value is the full pass's.
//! * **The plan** runs IronCalc's own evaluator over the cone alone
//!   ([`Model::evaluate_partial`]). It falls back to the full pass early when
//!   the last pass found a cycle, an anchor is blocked, the edit writes into
//!   an array larger than one cell or into a spill cell, more than half the
//!   formulas are dirty, or the batch is not cell writes; and late when the
//!   written cells change which cells are anchors or the partial pass meets a
//!   restart, a cycle or a reshape. A late fallback runs the full pass from
//!   the pre-batch sheet, which the partial pass leaves as it found it.
//! * **The diff** is taken over the cone and the edited cells and areas
//!   alone: no cell outside them was written.
use engine_base::expressions::token::Error;
use engine_base::expressions::types::CellReferenceIndex;
use engine_base::types::{ArrayKind, Cell, FormulaValue};
use engine_base::Model;

use crate::lineage::{mentions_at, static_mentions, FxMap, Mentions, Rect};
use crate::Key;

/// Ranges at least this many columns wide go to the wide list.
const NARROW: i32 = 8;

/// The dependency index of one workbook, kept by its caller from one write to
/// the next and handed back to [`crate::Workbook::apply_batch_incremental`].
/// Valid only for the workbook it was built for, as long as nothing else
/// changes it: the caller drops it on any other change.
#[derive(Default)]
pub struct Incremental {
    ids: FxMap<Key, u32>,
    keys: Vec<Key>,
    live: Vec<bool>,
    always: Vec<bool>,
    rects: Vec<Vec<Rect>>,
    always_ids: Vec<u32>,
    mark: Vec<u32>,
    stamp: u32,
    points: FxMap<Key, Vec<u32>>,
    columns: FxMap<(u32, i32), Column>,
    wide: Vec<(Rect, u32)>,
    entries: usize,
    formulas: usize,
    /// Whether a dynamic anchor holds `#SPILL!` after the last pass.
    pub(crate) blocked: bool,
}

/// The row spans of one column, sorted by first row on first query after a
/// change, with the running maximum of their last rows.
#[derive(Default)]
struct Column {
    spans: Vec<(i32, i32, u32)>,
    reach: Vec<i32>,
    sorted: bool,
}

impl Column {
    fn hits(&mut self, row: i32, out: &mut Vec<u32>) {
        if !self.sorted {
            self.spans.sort_unstable();
            self.reach.clear();
            let mut most = i32::MIN;
            for span in &self.spans {
                most = most.max(span.1);
                self.reach.push(most);
            }
            self.sorted = true;
        }
        let end = self.spans.partition_point(|span| span.0 <= row);
        for i in (0..end).rev() {
            if self.reach[i] < row {
                break;
            }
            if self.spans[i].1 >= row {
                out.push(self.spans[i].2);
            }
        }
    }
}

/// Whether a dynamic anchor of the last pass holds `#SPILL!`.
pub(crate) fn blocked(model: &Model<'static>) -> bool {
    model.anchor_order().iter().any(|a| {
        matches!(
            model.workbook.worksheets[a.sheet as usize].cell(a.row, a.column).as_deref(),
            Some(Cell::ArrayFormula {
                kind: ArrayKind::Dynamic,
                v: FormulaValue::Error { ei: Error::SPILL, .. },
                ..
            })
        )
    })
}

/// The area (width, height) of the array formula at `key`, if one is there.
pub(crate) fn array_area(model: &Model<'static>, (sheet, row, col): Key) -> Option<(i32, i32)> {
    match model.workbook.worksheets.get(sheet as usize)?.cell(row, col).as_deref() {
        Some(Cell::ArrayFormula { r, .. }) => Some(*r),
        _ => None,
    }
}

pub(crate) fn cell_ref((sheet, row, column): Key) -> CellReferenceIndex {
    CellReferenceIndex { sheet, row, column }
}

impl Incremental {
    /// The index of every formula `model` stores. The model must hold what an
    /// evaluation left.
    pub(crate) fn build(model: &Model<'static>) -> Self {
        let mut index = Incremental::default();
        for (key, mentions) in static_mentions(model) {
            index.insert(key, mentions);
        }
        index.blocked = blocked(model);
        index
    }

    /// Mentions held: one per mentioned area of every formula.
    pub fn entries(&self) -> usize {
        self.entries
    }

    /// Formulas indexed.
    pub(crate) fn formulas(&self) -> usize {
        self.formulas
    }

    fn insert(&mut self, key: Key, mentions: Mentions) {
        let id = match self.ids.get(&key) {
            Some(&id) => id,
            None => {
                let id = self.keys.len() as u32;
                self.ids.insert(key, id);
                self.keys.push(key);
                self.live.push(false);
                self.always.push(false);
                self.rects.push(Vec::new());
                self.mark.push(0);
                id
            }
        };
        let i = id as usize;
        self.live[i] = true;
        self.formulas += 1;
        if mentions.dynamic || mentions.unbounded || mentions.volatile {
            self.always[i] = true;
            self.always_ids.push(id);
        }
        for r in &mentions.areas {
            self.entries += 1;
            if r.r1 == r.r2 && r.c1 == r.c2 {
                self.points.entry((r.sheet, r.r1, r.c1)).or_default().push(id);
            } else if r.c2 - r.c1 < NARROW {
                for c in r.c1..=r.c2 {
                    let column = self.columns.entry((r.sheet, c)).or_default();
                    column.spans.push((r.r1, r.r2, id));
                    column.sorted = false;
                }
            } else {
                self.wide.push((*r, id));
            }
        }
        self.rects[i] = mentions.areas;
    }

    fn remove(&mut self, key: Key) {
        let Some(&id) = self.ids.get(&key) else {
            return;
        };
        let i = id as usize;
        if !self.live[i] {
            return;
        }
        self.live[i] = false;
        self.formulas -= 1;
        if self.always[i] {
            self.always[i] = false;
            self.always_ids.retain(|x| *x != id);
        }
        for r in std::mem::take(&mut self.rects[i]) {
            self.entries -= 1;
            if r.r1 == r.r2 && r.c1 == r.c2 {
                if let Some(ids) = self.points.get_mut(&(r.sheet, r.r1, r.c1)) {
                    ids.retain(|x| *x != id);
                }
            } else if r.c2 - r.c1 < NARROW {
                for c in r.c1..=r.c2 {
                    if let Some(column) = self.columns.get_mut(&(r.sheet, c)) {
                        column.spans.retain(|span| span.2 != id);
                        column.sorted = false;
                    }
                }
            } else {
                self.wide.retain(|(_, x)| *x != id);
            }
        }
    }

    /// Re-reads the formulas now stored at `keys`.
    pub(crate) fn update(&mut self, model: &Model<'static>, keys: &[Key]) {
        for key in keys {
            self.remove(*key);
        }
        for (key, mentions) in mentions_at(model, keys) {
            if let Some(mentions) = mentions {
                self.insert(key, mentions);
            }
        }
    }

    /// The formulas of the cone of `edited`, or `None` as soon as there are
    /// more than `limit` of them.
    pub(crate) fn cone(&mut self, model: &Model<'static>, edited: &[Key], limit: usize) -> Option<Vec<Key>> {
        self.stamp = self.stamp.wrapping_add(1);
        if self.stamp == 0 {
            self.mark.iter_mut().for_each(|m| *m = 0);
            self.stamp = 1;
        }
        let mut cone: Vec<u32> = Vec::new();
        let mut queue: Vec<Key> = edited.to_vec();
        let mut found: Vec<u32> = edited.iter().filter_map(|k| self.ids.get(k).copied()).collect();
        found.extend(self.always_ids.iter().copied());
        loop {
            for id in found.drain(..) {
                let i = id as usize;
                if !self.live[i] || self.mark[i] == self.stamp {
                    continue;
                }
                self.mark[i] = self.stamp;
                cone.push(id);
                if cone.len() > limit {
                    return None;
                }
                let key = self.keys[i];
                queue.push(key);
                if let Some((width, height)) = array_area(model, key) {
                    for row in key.1..key.1 + height {
                        for col in key.2..key.2 + width {
                            if (row, col) != (key.1, key.2) {
                                queue.push((key.0, row, col));
                            }
                        }
                    }
                }
            }
            let Some(p) = queue.pop() else {
                break;
            };
            if let Some(ids) = self.points.get(&p) {
                found.extend_from_slice(ids);
            }
            if let Some(column) = self.columns.get_mut(&(p.0, p.2)) {
                column.hits(p.1, &mut found);
            }
            for (r, id) in &self.wide {
                if r.sheet == p.0 && r.r1 <= p.1 && p.1 <= r.r2 && r.c1 <= p.2 && p.2 <= r.c2 {
                    found.push(*id);
                }
            }
        }
        Some(cone.into_iter().map(|id| self.keys[id as usize]).collect())
    }
}

/// What one write cost and which path computed it (M13 §5 W1).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Work {
    /// The partial pass computed the write.
    pub incremental: bool,
    /// Why it did not, when the incremental path was asked for.
    pub fallback: Option<&'static str>,
    /// Formulas the partial pass evaluated (also when it then fell back).
    pub partial: usize,
    /// Whether a full pass ran.
    pub full: bool,
    /// Cells the engine read for the diff, when it read the plan's cells
    /// rather than the whole workbook before and after.
    pub cells_read: Option<usize>,
    /// Mentions in the index after the write (0 without one).
    pub index_entries: usize,
}

#[cfg(all(test, feature = "tier3_full"))]
mod tests {
    use super::*;
    use crate::{CellValue, Edit, Workbook};

    fn set(row: i32, col: i32, input: &str) -> Edit {
        Edit::Set { sheet_id: 1, row, col, input: input.to_string() }
    }

    /// Two copies of a workbook, one written through the incremental path.
    struct Pair {
        full: Workbook,
        incremental: Workbook,
        index: Option<Incremental>,
        tx: i64,
    }

    impl Pair {
        fn new(names: &[(&str, &str)]) -> Pair {
            let names: Vec<(String, String)> = names.iter().map(|(n, e)| (n.to_string(), e.to_string())).collect();
            let sheets = [(1, "Sheet1".to_string())];
            Pair {
                full: Workbook::with_schema(&sheets, &names).unwrap(),
                incremental: Workbook::with_schema(&sheets, &names).unwrap(),
                index: None,
                tx: 0,
            }
        }

        /// Writes `ops` to both; checks the diffs, deltas and every value
        /// agree, and returns the incremental side's work.
        fn write(&mut self, ops: Vec<Edit>) -> Work {
            self.tx += 1;
            let (clock, seed) = (1_700_000_000_000 + self.tx * 61_000, 7 + self.tx as u64);
            let (diff, delta) = self.full.apply_batch(ops.clone(), clock, seed).unwrap();
            let (diff2, delta2, work) =
                self.incremental.apply_batch_incremental(ops, clock, seed, &mut self.index).unwrap();
            assert_eq!(serde_json::to_string(&diff).unwrap(), serde_json::to_string(&diff2).unwrap());
            assert_eq!(serde_json::to_string(&delta).unwrap(), serde_json::to_string(&delta2).unwrap());
            let a = self.full.values().unwrap();
            let b = self.incremental.values().unwrap();
            assert_eq!(a.len(), b.len());
            for (key, value) in &a {
                assert!(b.get(key).is_some_and(|v| v.same(value)), "{key:?}: {value:?} vs {:?}", b.get(key));
            }
            work
        }
    }

    #[test]
    fn a_leaf_edit_recalculates_its_cone_alone() {
        let mut pair = Pair::new(&[("Rate", "=Sheet1!$A$1")]);
        let mut setup = vec![set(1, 1, "0.1")];
        for row in 2..=40 {
            setup.push(set(row, 1, &row.to_string()));
            setup.push(set(row, 2, &format!("=A{row}*(1+Rate)")));
            setup.push(set(row, 3, &format!("=B{row}*2")));
        }
        setup.push(set(1, 4, "=SUM(C2:C40)"));
        assert!(!pair.write(setup).incremental);
        let work = pair.write(vec![set(7, 1, "70")]);
        assert!(work.incremental, "{work:?}");
        assert_eq!(work.partial, 3);
        assert!(!work.full);
        assert!(work.index_entries > 0);
        // A named input reaches every row, more than half the formulas.
        let work = pair.write(vec![set(1, 1, "0.2")]);
        assert_eq!(work.fallback, Some("large"));
        assert!(pair.write(vec![set(9, 3, "=B9*3"), set(10, 1, "")]).incremental);
        assert!(pair.write(vec![set(9, 3, "5")]).incremental);
        assert!(pair.write(vec![set(11, 2, "=A11*(2+Rate)")]).incremental);
        // A formula that mentions a name is stored as a 1x1 dynamic anchor:
        // typing a plain formula over it changes which cells are anchors.
        assert_eq!(pair.write(vec![set(12, 2, "=A12*3")]).fallback, Some("anchor-set"));
        assert!(pair.write(vec![set(12, 1, "1")]).incremental);
    }

    #[test]
    fn volatile_and_computed_references_are_always_dirty() {
        let mut pair = Pair::new(&[]);
        let mut setup = vec![set(1, 1, "=RAND()"), set(1, 2, "=A1*10"), set(2, 1, "=NOW()"), set(3, 1, "3")];
        setup.push(set(3, 2, "=SUM(OFFSET(D1,0,0,A3,1))"));
        setup.push(set(4, 2, "=INDIRECT(\"D\"&A3)"));
        for row in 1..=30 {
            setup.push(set(row, 4, &row.to_string()));
            setup.push(set(row, 5, &format!("=D{row}+1")));
        }
        pair.write(setup);
        for (row, input) in [(5, "9"), (2, "8"), (3, "5"), (12, "x"), (3, "")] {
            let work = pair.write(vec![set(row, 4, input)]);
            assert!(work.incremental, "{work:?}");
        }
        assert!(pair.write(vec![]).incremental);
    }

    #[test]
    fn spills_keep_their_area_or_fall_back() {
        let mut pair = Pair::new(&[]);
        let mut setup = vec![set(1, 1, "3"), set(1, 2, "=SEQUENCE(A1)*A2"), set(2, 1, "2"), set(1, 3, "=SUM(B1#)")];
        setup.push(set(1, 4, "=B2+1"));
        for row in 1..=20 {
            setup.push(set(row, 6, &row.to_string()));
            setup.push(set(row, 7, &format!("=F{row}*2")));
        }
        pair.write(setup);
        assert!(pair.write(vec![set(2, 1, "5")]).incremental);
        assert_eq!(pair.write(vec![set(1, 1, "4")]).fallback, Some("reshaped"));
        assert_eq!(pair.write(vec![set(3, 2, "x")]).fallback, Some("edits-array"));
        assert_eq!(pair.write(vec![set(5, 6, "1")]).fallback, Some("blocked-anchor"));
        pair.write(vec![set(3, 2, "")]);
        assert_eq!(pair.write(vec![set(10, 8, "=SEQUENCE(2)")]).fallback, Some("anchor-set"));
        assert!(pair.write(vec![set(2, 1, "6")]).incremental);
    }

    #[test]
    fn cycles_fall_back_until_they_are_broken() {
        let mut pair = Pair::new(&[]);
        let mut setup = vec![set(1, 1, "1"), set(1, 2, "=A1+1")];
        for row in 1..=10 {
            setup.push(set(row, 5, &row.to_string()));
            setup.push(set(row, 6, &format!("=E{row}")));
        }
        pair.write(setup);
        assert_eq!(pair.write(vec![set(1, 1, "=B1")]).fallback, Some("cycle-found"));
        assert_eq!(pair.write(vec![set(3, 5, "7")]).fallback, Some("cycle-before"));
        assert_eq!(pair.write(vec![set(1, 1, "2")]).fallback, Some("cycle-before"));
        assert!(pair.write(vec![set(3, 5, "8")]).incremental);
        assert_eq!(pair.full.cell_value(0, 1, 2).unwrap(), CellValue::Number(3.0));
    }

    #[test]
    fn whole_columns_and_wide_ranges_reach_their_readers() {
        let mut pair = Pair::new(&[]);
        let mut setup = vec![set(1, 3, "=SUM(A:A)"), set(2, 3, "=SUMIFS(A:A,B:B,\"x\")"), set(3, 3, "=SUM(D1:Z3)")];
        for row in 1..=30 {
            setup.push(set(row, 1, &row.to_string()));
            setup.push(set(row, 2, if row % 2 == 0 { "x" } else { "y" }));
            setup.push(set(row, 30, &format!("=A{row}")));
        }
        pair.write(setup);
        for edit in [set(500, 1, "5"), set(4, 2, "x"), set(2, 20, "9"), set(4, 2, "")] {
            assert!(pair.write(vec![edit]).incremental);
        }
    }
}
