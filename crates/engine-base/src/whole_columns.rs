//! M9b (docs/contracts/m9b.md): whole columns inside operators and
//! element-wise functions, as in `SUM(A:A*2)` or `SUMPRODUCT((A:A="x")*B:B)`.
//!
//! Every row of a column below the sheet's used area is empty, so every row
//! of an element-wise expression over it is the same there. The expression is
//! evaluated over the used rows and one row more, and that last row stands
//! for all the rows below it: the value is pristine's, element for element,
//! without the array of 1,048,576 rows. While that evaluation runs, an array
//! of the cut's height counts as a whole column in the operators' 1E6-element
//! limit (`full_rows`), so `A:A*1:1` is refused as it always was.
//!
//! The functions that take such an expression as an argument (SUM, COUNT,
//! AVERAGE, MIN, MAX, SUMPRODUCT, and XLOOKUP for its lookup and return
//! arrays) walk the rows with `Lines::iter`, the last one repeated down to
//! the sheet's last row. Anything else evaluates as before.

use std::cell::Cell;

use crate::calc_result::CalcResult;
use crate::constants::{LAST_COLUMN, LAST_ROW};
use crate::expressions::parser::{ArrayNode, Node};
use crate::expressions::token::Error;
use crate::expressions::types::CellReferenceIndex;
use crate::functions::Function;
use crate::model::Model;

thread_local! {
    /// The height of the cut being evaluated, if any.
    static CUT: Cell<Option<usize>> = const { Cell::new(None) };
}

/// The rows an array of `rows` rows stands for in the operators' size limit:
/// a whole column if it has the height of the cut being evaluated, its own
/// rows otherwise.
pub(crate) fn full_rows(rows: usize) -> usize {
    match CUT.with(Cell::get) {
        Some(cut) if rows == cut => LAST_ROW as usize,
        _ => rows,
    }
}

/// Puts back the cut that was current before, when dropped.
struct Restore(Option<usize>);

impl Drop for Restore {
    fn drop(&mut self) {
        CUT.with(|cut| cut.set(self.0));
    }
}

/// An array as tall as the sheet whose rows past the first ones all repeat
/// the last of them.
pub(crate) struct Lines {
    rows: Vec<Vec<ArrayNode>>,
    height: usize,
}

impl Lines {
    /// Every row, top to bottom.
    pub(crate) fn iter(&self) -> impl Iterator<Item = &Vec<ArrayNode>> {
        let last = &self.rows[self.rows.len() - 1];
        self.rows
            .iter()
            .chain(std::iter::repeat_n(last, self.height - self.rows.len()))
    }

    pub(crate) fn height(&self) -> usize {
        self.height
    }

    pub(crate) fn width(&self) -> usize {
        self.rows[0].len()
    }

    /// The rows given explicitly; the last one repeats down to `height`.
    pub(crate) fn into_rows(self) -> Vec<Vec<ArrayNode>> {
        self.rows
    }
}

/// What an argument over whole columns is: rows as tall as the sheet, or a
/// value that is not, such as an error or a refusal.
pub(crate) enum WholeColumns {
    Lines(Lines),
    Value(CalcResult),
}

/// What an expression reads: the whole columns, as (sheet, first column, last
/// column), and the height of the tallest other array in it.
#[derive(Default)]
struct Scan {
    columns: Vec<(u32, i32, i32)>,
    height: usize,
}

/// Functions that work element by element on a range or an array, reading
/// each cell of a range as an array element.
fn element_wise(kind: &Function) -> bool {
    use Function::*;
    matches!(
        kind,
        If | Iferror
            | Abs
            | Ifna
            | Isnumber
            | Istext
            | Isnontext
            | Islogical
            | Isblank
            | Iserror
            | Iserr
            | Isna
            | Len
            | Left
            | Right
            | Mid
            | Lower
            | Upper
            | Trim
    )
}

/// Functions whose value is a single one whatever their arguments.
fn single_valued(kind: &Function) -> bool {
    use Function::*;
    matches!(
        kind,
        Sum | Sumproduct | Average | Count | Counta | Max | Min | Rows | Columns
    )
}

/// The area a range node refers to from `cell`, as the evaluation finds it:
/// (sheet, row1, column1, row2, column2).
fn area(node: &Node, cell: CellReferenceIndex) -> Option<(u32, i32, i32, i32, i32)> {
    let Node::RangeKind {
        sheet_index,
        row1,
        column1,
        row2,
        column2,
        absolute_row1,
        absolute_column1,
        absolute_row2,
        absolute_column2,
        ..
    } = node
    else {
        return None;
    };
    let offset = |value: i32, absolute: bool, by: i32| if absolute { value } else { value + by };
    let r1 = offset(*row1, *absolute_row1, cell.row);
    let r2 = offset(*row2, *absolute_row2, cell.row);
    let c1 = offset(*column1, *absolute_column1, cell.column);
    let c2 = offset(*column2, *absolute_column2, cell.column);
    Some((*sheet_index, r1.min(r2), c1.min(c2), r1.max(r2), c1.max(c2)))
}

fn is_whole_column((_, r1, c1, r2, c2): (u32, i32, i32, i32, i32)) -> bool {
    r1 == 1 && r2 == LAST_ROW && !(c1 == 1 && c2 == LAST_COLUMN)
}

/// Whether `node` is an element-wise expression this module evaluates over
/// a cut, recording what it reads.
fn scan(node: &Node, cell: CellReferenceIndex, scan_: &mut Scan) -> bool {
    use Node::*;
    match node {
        RangeKind { .. } => {
            let Some(found) = area(node, cell) else {
                return false;
            };
            let (sheet, r1, c1, r2, c2) = found;
            if r1 == 1 && r2 == LAST_ROW && c1 == 1 && c2 == LAST_COLUMN {
                return false;
            }
            if is_whole_column(found) {
                scan_.columns.push((sheet, c1, c2));
            } else {
                scan_.height = scan_.height.max((r2 - r1 + 1).max(1) as usize);
            }
            true
        }
        ArrayKind(array) => {
            scan_.height = scan_.height.max(array.len());
            true
        }
        ReferenceKind { .. }
        | NumberKind(_)
        | StringKind(_)
        | BooleanKind(_)
        | ErrorKind(_)
        | EmptyArgKind
        | ImplicitIntersection { .. } => true,
        OpSumKind { left, right, .. }
        | OpProductKind { left, right, .. }
        | OpPowerKind { left, right }
        | OpConcatenateKind { left, right }
        | CompareKind { left, right, .. } => scan(left, cell, scan_) && scan(right, cell, scan_),
        UnaryKind { right, .. } => scan(right, cell, scan_),
        FunctionKind { kind, args } if element_wise(kind) => {
            args.iter().all(|arg| scan(arg, cell, scan_))
        }
        FunctionKind { kind, .. } => single_valued(kind),
        _ => false,
    }
}

/// Whether `node` reads a whole column.
fn reads_whole_column(node: &Node, cell: CellReferenceIndex) -> bool {
    let mut found = Scan::default();
    scan(node, cell, &mut found);
    !found.columns.is_empty()
}

impl Model<'_> {
    /// An argument that is an element-wise expression over whole columns,
    /// evaluated over the sheet's used rows and one more; `None` for any
    /// other argument, which the caller evaluates as before. `bare` takes a
    /// whole column on its own too (SUMPRODUCT reads it as an array).
    #[inline(never)]
    pub(crate) fn whole_columns(
        &mut self,
        node: &Node,
        cell: CellReferenceIndex,
        bare: bool,
    ) -> Option<WholeColumns> {
        match node {
            Node::RangeKind { .. } if bare => {}
            Node::OpSumKind { .. }
            | Node::OpProductKind { .. }
            | Node::OpPowerKind { .. }
            | Node::OpConcatenateKind { .. }
            | Node::CompareKind { .. }
            | Node::UnaryKind { .. }
            | Node::FunctionKind { .. } => {}
            _ => return None,
        }
        let mut found = Scan::default();
        if !scan(node, cell, &mut found) || found.columns.is_empty() {
            return None;
        }
        let mut used = found.height;
        for &(sheet, _, _) in &found.columns {
            let dimension = self.workbook.worksheet(sheet).ok()?.dimension();
            used = used.max(dimension.max_row.max(1) as usize);
        }
        let cut = (used + 1).max(2);
        if cut >= LAST_ROW as usize {
            return None;
        }
        // The rows below the cut are read, and read empty: a spill into them
        // must restart the pass, however the used area changes meanwhile.
        for &(sheet, column1, column2) in &found.columns {
            self.record_seen_empty_range(sheet, cut as i32 + 1, column1, LAST_ROW, column2);
        }
        // Everything the expression reads is evaluated first, in its order,
        // so that no other formula runs while arrays of the cut's height
        // stand for whole columns.
        // Once evaluation starts the expression is always cut, so that
        // nothing it reads runs twice. A value without a literal becomes a
        // node that only reads cells: a cell below the cut is empty.
        let (sheet, column, _) = found.columns[0];
        let empty = absolute_range(sheet, (LAST_ROW, column), (LAST_ROW, column));
        let node = self.cut_node(node, cell, cut, &empty);
        let result = {
            let _restore = Restore(CUT.with(|current| current.replace(Some(cut))));
            self.evaluate_node_in_context(&node, cell)
        };
        let height = LAST_ROW as usize;
        Some(match result {
            CalcResult::Array(rows) if rows.len() == cut => {
                WholeColumns::Lines(Lines { rows, height })
            }
            CalcResult::Range { left, right }
                if bare && left.row == 1 && right.row == cut as i32 =>
            {
                let rows = self.evaluate_range(left, right);
                WholeColumns::Lines(Lines { rows, height })
            }
            value => WholeColumns::Value(value),
        })
    }

    /// `node` with every whole column cut to its first `cut` rows, and every
    /// single-valued function or implicit intersection replaced by its value.
    /// What it reads is evaluated now, before the cut applies.
    fn cut_node(
        &mut self,
        node: &Node,
        cell: CellReferenceIndex,
        cut: usize,
        empty: &Node,
    ) -> Node {
        use Node::*;
        let pair = |model: &mut Self, left: &Node, right: &Node| {
            (
                Box::new(model.cut_node(left, cell, cut, empty)),
                Box::new(model.cut_node(right, cell, cut, empty)),
            )
        };
        match node {
            RangeKind {
                sheet_name,
                sheet_index,
                absolute_column1,
                column1,
                absolute_column2,
                column2,
                ..
            } => match area(node, cell) {
                Some(found @ (sheet, _, first, _, last)) if is_whole_column(found) => {
                    let corner = |row, column| CellReferenceIndex { sheet, row, column };
                    self.evaluate_range(corner(1, first), corner(cut as i32, last));
                    RangeKind {
                        sheet_name: sheet_name.clone(),
                        sheet_index: *sheet_index,
                        absolute_row1: true,
                        absolute_column1: *absolute_column1,
                        row1: 1,
                        column1: *column1,
                        absolute_row2: true,
                        absolute_column2: *absolute_column2,
                        row2: cut as i32,
                        column2: *column2,
                    }
                }
                _ => self.read_reference(node, cell),
            },
            ReferenceKind { .. } => self.read_reference(node, cell),
            OpSumKind { kind, left, right } => {
                let (left, right) = pair(self, left, right);
                OpSumKind {
                    kind: kind.clone(),
                    left,
                    right,
                }
            }
            OpProductKind { kind, left, right } => {
                let (left, right) = pair(self, left, right);
                OpProductKind {
                    kind: kind.clone(),
                    left,
                    right,
                }
            }
            OpPowerKind { left, right } => {
                let (left, right) = pair(self, left, right);
                OpPowerKind { left, right }
            }
            OpConcatenateKind { left, right } => {
                let (left, right) = pair(self, left, right);
                OpConcatenateKind { left, right }
            }
            CompareKind { kind, left, right } => {
                let (left, right) = pair(self, left, right);
                CompareKind {
                    kind: kind.clone(),
                    left,
                    right,
                }
            }
            UnaryKind { kind, right } => UnaryKind {
                kind: kind.clone(),
                right: Box::new(self.cut_node(right, cell, cut, empty)),
            },
            // A condition without a whole column is evaluated now: if it is
            // a single value, only the arm it picks is read, as IF reads it.
            FunctionKind {
                kind: kind @ Function::If,
                args,
            } if (2..=3).contains(&args.len()) && !reads_whole_column(&args[0], cell) => {
                match self.evaluate_node_in_context(&args[0], cell) {
                    condition @ (CalcResult::Range { .. } | CalcResult::Array(_)) => {
                        let condition = self.value_node(condition, empty);
                        self.cut_arguments(kind, condition, &args[1..], cell, cut, empty)
                    }
                    error @ CalcResult::Error { .. } => self.value_node(error, empty),
                    value => match self.cast_to_bool(value, cell) {
                        Ok(true) => self.cut_node(&args[1], cell, cut, empty),
                        Ok(false) => match args.get(2) {
                            Some(arm) => self.cut_node(arm, cell, cut, empty),
                            None => BooleanKind(false),
                        },
                        Err(error) => self.value_node(error, empty),
                    },
                }
            }
            // Likewise a value without a whole column: the fallback is read
            // only if the value is an array or an error the function handles.
            FunctionKind {
                kind: kind @ (Function::Iferror | Function::Ifna),
                args,
            } if args.len() == 2 && !reads_whole_column(&args[0], cell) => {
                match self.evaluate_node_in_context(&args[0], cell) {
                    value @ (CalcResult::Range { .. } | CalcResult::Array(_)) => {
                        let value = self.value_node(value, empty);
                        self.cut_arguments(kind, value, &args[1..], cell, cut, empty)
                    }
                    CalcResult::Error { error, .. }
                        if *kind == Function::Iferror || error == Error::NA =>
                    {
                        self.cut_node(&args[1], cell, cut, empty)
                    }
                    value => self.value_node(value, empty),
                }
            }
            FunctionKind { kind, args } if element_wise(kind) => FunctionKind {
                kind: kind.clone(),
                args: args
                    .iter()
                    .map(|arg| self.cut_node(arg, cell, cut, empty))
                    .collect(),
            },
            FunctionKind { .. } | ImplicitIntersection { .. } => {
                let value = self.evaluate_node_in_context(node, cell);
                self.value_node(value, empty)
            }
            other => other.clone(),
        }
    }

    /// A function node whose first argument is `first`, already evaluated,
    /// and whose other arguments are `rest`, cut.
    fn cut_arguments(
        &mut self,
        kind: &Function,
        first: Node,
        rest: &[Node],
        cell: CellReferenceIndex,
        cut: usize,
        empty: &Node,
    ) -> Node {
        let mut args = vec![first];
        for arg in rest {
            args.push(self.cut_node(arg, cell, cut, empty));
        }
        Node::FunctionKind {
            kind: kind.clone(),
            args,
        }
    }

    /// A reference or range, its cells evaluated now.
    fn read_reference(&mut self, node: &Node, cell: CellReferenceIndex) -> Node {
        if let CalcResult::Range { left, right } = self.evaluate_node_in_context(node, cell) {
            self.evaluate_range(left, right);
        }
        node.clone()
    }

    /// A node that evaluates to `value` without evaluating anything else:
    /// `empty` for an empty cell.
    fn value_node(&mut self, value: CalcResult, empty: &Node) -> Node {
        match value {
            CalcResult::Number(value) => Node::NumberKind(value),
            CalcResult::Boolean(value) => Node::BooleanKind(value),
            CalcResult::String(value) => Node::StringKind(value.replace('"', "\"\"")),
            CalcResult::Error { error, .. } => Node::ErrorKind(error),
            CalcResult::Range { left, right } => {
                self.evaluate_range(left, right);
                absolute_range(
                    left.sheet,
                    (left.row, left.column),
                    (right.row, right.column),
                )
            }
            CalcResult::Array(array) => Node::ArrayKind(array),
            CalcResult::EmptyCell => empty.clone(),
            CalcResult::EmptyArg => Node::EmptyArgKind,
            CalcResult::Union(_) | CalcResult::Lambda(_) => Node::ErrorKind(Error::VALUE),
        }
    }
}

/// The range from `first` to `last`, (row, column), on `sheet`.
fn absolute_range(sheet: u32, first: (i32, i32), last: (i32, i32)) -> Node {
    Node::RangeKind {
        sheet_name: None,
        sheet_index: sheet,
        absolute_row1: true,
        absolute_column1: true,
        row1: first.0,
        column1: first.1,
        absolute_row2: true,
        absolute_column2: true,
        row2: last.0,
        column2: last.1,
    }
}
