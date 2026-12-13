use crate::expressions::parser::ArrayNode;
use crate::expressions::types::CellReferenceIndex;
use crate::whole_columns::{Lines, WholeColumns};
use crate::{
    calc_result::CalcResult, expressions::parser::Node, expressions::token::Error, model::Model,
};

use super::{
    binary_search::{
        binary_search_descending_or_greater, binary_search_descending_or_smaller,
        binary_search_or_greater, binary_search_or_smaller,
    },
    util::{compare_values, from_wildcard_to_regex, result_matches_regex},
};

#[derive(PartialEq, Clone, Copy)]
enum SearchMode {
    StartAtFirstItem = 1,
    StartAtLastItem = -1,
    BinarySearchDescending = -2,
    BinarySearchAscending = 2,
}

#[derive(PartialEq, Clone, Copy)]
enum MatchMode {
    ExactMatchSmaller = -1,
    ExactMatch = 0,
    ExactMatchLarger = 1,
    WildcardMatch = 2,
}

// lookup_value in array, match_mode search_mode
fn linear_search(
    lookup_value: &CalcResult,
    array: &[CalcResult],
    search_mode: SearchMode,
    match_mode: MatchMode,
) -> Option<usize> {
    let length = array.len();

    match match_mode {
        MatchMode::ExactMatch => {
            // exact match
            for l in 0..length {
                let index = if search_mode == SearchMode::StartAtFirstItem {
                    l
                } else {
                    length - l - 1
                };

                let value = &array[index];
                if compare_values(value, lookup_value) == 0 {
                    return Some(index);
                }
            }
            return None;
        }
        MatchMode::ExactMatchSmaller | MatchMode::ExactMatchLarger => {
            // exact match, if none found return the next smaller/larger item
            let mut found_index = 0;
            let mut approx = None;
            let m_mode = match_mode as i32;
            for l in 0..length {
                let index = if search_mode == SearchMode::StartAtFirstItem {
                    l
                } else {
                    length - l - 1
                };

                let value = &array[index];
                let c = compare_values(value, lookup_value);
                if c == 0 {
                    return Some(index);
                } else if c == m_mode {
                    match approx {
                        None => {
                            approx = Some(value.clone());
                            found_index = index;
                        }
                        Some(ref p) => {
                            if compare_values(p, value) == m_mode {
                                approx = Some(value.clone());
                                found_index = index;
                            }
                        }
                    }
                }
            }
            if approx.is_none() {
                return None;
            } else {
                return Some(found_index);
            }
        }
        MatchMode::WildcardMatch => {
            let result_matches: Box<dyn Fn(&CalcResult) -> bool> =
                if let CalcResult::String(s) = &lookup_value {
                    if let Ok(reg) = from_wildcard_to_regex(&s.to_lowercase(), true) {
                        Box::new(move |x| result_matches_regex(x, &reg))
                    } else {
                        Box::new(move |_| false)
                    }
                } else {
                    Box::new(move |x| compare_values(x, lookup_value) == 0)
                };
            for l in 0..length {
                let index = if search_mode == SearchMode::StartAtFirstItem {
                    l
                } else {
                    length - l - 1
                };
                let value = &array[index];
                if result_matches(value) {
                    return Some(index);
                }
            }
        }
    }
    None
}

/// An array element as the value it stands for.
fn element(node: &ArrayNode, cell: CellReferenceIndex) -> CalcResult {
    match node {
        ArrayNode::Number(n) => CalcResult::Number(*n),
        ArrayNode::Boolean(b) => CalcResult::Boolean(*b),
        ArrayNode::String(s) => CalcResult::String(s.clone()),
        ArrayNode::Error(error) => CalcResult::new_error(error.clone(), cell, String::new()),
        ArrayNode::Empty => CalcResult::EmptyCell,
    }
}

/// What XLOOKUP returns from: a range, an array, or an array over whole
/// columns whose last row repeats.
enum Returned {
    Range(CellReferenceIndex, CellReferenceIndex),
    Array(Vec<Vec<ArrayNode>>),
    Lines(Lines),
}

impl<'a> Model<'a> {
    /// M9b: XLOOKUP over a lookup array that is computed (`B:B&C:C`,
    /// `C1:C4*2`), as Excel does it. `Err` hands any other lookup array, as
    /// evaluated, back to the range path. Over whole columns the rows past the
    /// used area are one repeated row: a search from the first item meets it
    /// first at the first of them, one from the last item at the sheet's last
    /// row.
    #[inline(never)]
    fn xlookup_computed(
        &mut self,
        args: &[Node],
        lookup_value: &CalcResult,
        if_not_found: &CalcResult,
        match_mode: MatchMode,
        search_mode: SearchMode,
        cell: CellReferenceIndex,
    ) -> Result<CalcResult, CalcResult> {
        let not_a_vector = || {
            Ok(CalcResult::new_error(
                Error::VALUE,
                cell,
                "Second argument must be a vector".to_string(),
            ))
        };
        // The lookup vector as given (its last element repeats down to
        // `length`), whether it runs down a column, and its length.
        let array = match self.whole_columns(&args[1], cell, false) {
            Some(WholeColumns::Lines(lines)) => Err(lines),
            Some(WholeColumns::Value(CalcResult::Array(array))) => Ok(array),
            Some(WholeColumns::Value(other)) => return Err(other),
            None => match self.evaluate_node_in_context(&args[1], cell) {
                CalcResult::Array(array) => Ok(array),
                other => return Err(other),
            },
        };
        let (mut values, vertical, length): (Vec<CalcResult>, bool, usize) = match array {
            Err(lines) => {
                if lines.width() != 1 {
                    return not_a_vector();
                }
                let length = lines.height();
                let values = lines
                    .into_rows()
                    .iter()
                    .map(|row| element(&row[0], cell))
                    .collect();
                (values, true, length)
            }
            Ok(array) => {
                let width = array.first().map_or(0, |row| row.len());
                let values: Vec<CalcResult> = if array.len() == 1 {
                    array[0].iter().map(|node| element(node, cell)).collect()
                } else if width == 1 {
                    array.iter().map(|row| element(&row[0], cell)).collect()
                } else {
                    return not_a_vector();
                };
                let length = values.len();
                (values, array.len() != 1, length)
            }
        };
        let expected = if vertical { (length, 1) } else { (1, length) };
        let returned = match self.whole_columns(&args[2], cell, false) {
            Some(WholeColumns::Lines(lines)) => Returned::Lines(lines),
            Some(WholeColumns::Value(value)) => match value {
                CalcResult::Range { left, right } => Returned::Range(left, right),
                CalcResult::Array(array) => Returned::Array(array),
                error @ CalcResult::Error { .. } => return Ok(error),
                _ => return Ok(range_expected(cell)),
            },
            None => match self.evaluate_node_in_context(&args[2], cell) {
                CalcResult::Range { left, right } => Returned::Range(left, right),
                CalcResult::Array(array) => Returned::Array(array),
                error @ CalcResult::Error { .. } => return Ok(error),
                _ => return Ok(range_expected(cell)),
            },
        };
        let shape = match &returned {
            Returned::Range(left, right) => (
                (right.row - left.row + 1) as usize,
                (right.column - left.column + 1) as usize,
            ),
            Returned::Array(array) => (array.len(), array.first().map_or(0, |row| row.len())),
            Returned::Lines(lines) => (lines.height(), lines.width()),
        };
        if shape != expected {
            return Ok(CalcResult::new_error(
                Error::VALUE,
                cell,
                "Arrays must be of the same size".to_string(),
            ));
        }
        let given = values.len();
        let index = match search_mode {
            SearchMode::StartAtFirstItem | SearchMode::StartAtLastItem => {
                match linear_search(lookup_value, &values, search_mode, match_mode) {
                    Some(index)
                        if search_mode == SearchMode::StartAtLastItem && index + 1 == given =>
                    {
                        length - 1
                    }
                    Some(index) => index,
                    None => return Ok(if_not_found.clone()),
                }
            }
            SearchMode::BinarySearchAscending | SearchMode::BinarySearchDescending => {
                if let Some(last) = values.last().cloned() {
                    values.resize(length, last);
                }
                let ascending = search_mode == SearchMode::BinarySearchAscending;
                let found = match (match_mode == MatchMode::ExactMatchLarger, ascending) {
                    (true, true) => binary_search_or_greater(lookup_value, &values),
                    (true, false) => binary_search_descending_or_greater(lookup_value, &values),
                    (false, true) => binary_search_or_smaller(lookup_value, &values),
                    (false, false) => binary_search_descending_or_smaller(lookup_value, &values),
                };
                let Some(index) = found else {
                    return Ok(if_not_found.clone());
                };
                let index = index as usize;
                match match_mode {
                    MatchMode::ExactMatch => {
                        if compare_values(&values[index], lookup_value) != 0 {
                            return Ok(if_not_found.clone());
                        }
                    }
                    MatchMode::ExactMatchSmaller | MatchMode::ExactMatchLarger => {}
                    MatchMode::WildcardMatch => {
                        return Ok(CalcResult::new_error(
                            Error::VALUE,
                            cell,
                            "Cannot use wildcard in binary search".to_string(),
                        ))
                    }
                }
                index
            }
        };
        let (row, column) = if vertical { (index, 0) } else { (0, index) };
        Ok(match returned {
            Returned::Range(left, _) => self.evaluate_cell(CellReferenceIndex {
                sheet: left.sheet,
                row: left.row + row as i32,
                column: left.column + column as i32,
            }),
            Returned::Array(array) => element(&array[row][column], cell),
            Returned::Lines(lines) => {
                let rows = lines.into_rows();
                element(&rows[row.min(rows.len() - 1)][column], cell)
            }
        })
    }
}

fn range_expected(cell: CellReferenceIndex) -> CalcResult {
    CalcResult::new_error(Error::VALUE, cell, "Range expected".to_string())
}

impl<'a> Model<'a> {
    /// The XLOOKUP function searches a range or an array, and then returns the item corresponding
    /// to the first match it finds. If no match exists, then XLOOKUP can return the closest (approximate) match.
    /// =XLOOKUP(lookup_value, lookup_array, return_array, [if_not_found], [match_mode], [search_mode])
    ///
    /// lookup_array and return_array must be column or row arrays and of the same dimension.
    /// Otherwise #VALUE! is returned
    /// [if_not_found]
    /// Where a valid match is not found, return the [if_not_found] text you supply.
    /// If a valid match is not found, and [if_not_found] is missing, #N/A is returned.
    ///
    /// [match_mode]
    /// Specify the match type:
    ///   *  0 - Exact match. If none found, return #N/A. This is the default.
    ///   * -1 - Exact match. If none found, return the next smaller item.
    ///   *  1 - Exact match. If none found, return the next larger item.
    ///   *  2 - A wildcard match where *, ?, and ~ have special meaning.
    ///
    /// [search_mode]
    /// Specify the search mode to use:
    ///   *  1 - Perform a search starting at the first item. This is the default.
    ///   * -1 - Perform a reverse search starting at the last item.
    ///   *  2 - Perform a binary search that relies on lookup_array being sorted
    ///      in ascending order. If not sorted, invalid results will be returned.
    ///   * -2 - Perform a binary search that relies on lookup_array being sorted
    ///     in descending order. If not sorted, invalid results will be returned.
    #[cfg_attr(all(target_arch = "wasm32", feature = "tier1_table"), inline(never))]
    pub(crate) fn fn_xlookup(&mut self, args: &[Node], cell: CellReferenceIndex) -> CalcResult {
        if args.len() < 3 || args.len() > 6 {
            return CalcResult::new_args_number_error(cell);
        }
        let lookup_value = self.evaluate_node_in_context(&args[0], cell);
        if lookup_value.is_error() {
            return lookup_value;
        }
        // Get optional arguments
        let if_not_found = if args.len() >= 4 {
            let v = self.evaluate_node_in_context(&args[3], cell);
            match v {
                CalcResult::EmptyArg => CalcResult::Error {
                    error: Error::NA,
                    origin: cell,
                    message: "Not found".to_string(),
                },
                _ => v,
            }
        } else {
            // default
            CalcResult::Error {
                error: Error::NA,
                origin: cell,
                message: "Not found".to_string(),
            }
        };
        let match_mode = if args.len() >= 5 {
            match self.get_number(&args[4], cell) {
                Ok(c) => match c.floor() as i32 {
                    -1 => MatchMode::ExactMatchSmaller,
                    1 => MatchMode::ExactMatchLarger,
                    0 => MatchMode::ExactMatch,
                    2 => MatchMode::WildcardMatch,
                    _ => {
                        return CalcResult::Error {
                            error: Error::VALUE,
                            origin: cell,
                            message: "Unexpected number".to_string(),
                        };
                    }
                },
                Err(s) => return s,
            }
        } else {
            // default
            MatchMode::ExactMatch
        };
        let search_mode = if args.len() == 6 {
            match self.get_number(&args[5], cell) {
                Ok(c) => match c.floor() as i32 {
                    1 => SearchMode::StartAtFirstItem,
                    -1 => SearchMode::StartAtLastItem,
                    -2 => SearchMode::BinarySearchDescending,
                    2 => SearchMode::BinarySearchAscending,
                    _ => {
                        return CalcResult::Error {
                            error: Error::ERROR,
                            origin: cell,
                            message: "Unexpected number".to_string(),
                        };
                    }
                },
                Err(s) => return s,
            }
        } else {
            // default
            SearchMode::StartAtFirstItem
        };
        // lookup_array
        let lookup_array = match self.xlookup_computed(
            args,
            &lookup_value,
            &if_not_found,
            match_mode,
            search_mode,
            cell,
        ) {
            Ok(found) => return found,
            Err(lookup_array) => lookup_array,
        };
        match lookup_array {
            CalcResult::Range { left, right } => {
                let is_row_vector = if left.row == right.row {
                    false
                } else if left.column == right.column {
                    true
                } else {
                    // second argument must be a vector
                    return CalcResult::Error {
                        error: Error::ERROR,
                        origin: cell,
                        message: "Second argument must be a vector".to_string(),
                    };
                };
                // return array
                match self.evaluate_node_in_context(&args[2], cell) {
                    CalcResult::Range {
                        left: result_left,
                        right: result_right,
                    } => {
                        if result_right.row - result_left.row != right.row - left.row
                            || result_right.column - result_left.column
                                != right.column - left.column
                        {
                            return CalcResult::Error {
                                error: Error::VALUE,
                                origin: cell,
                                message: "Arrays must be of the same size".to_string(),
                            };
                        }
                        let mut row2 = right.row;
                        let row1 = left.row;
                        let mut column2 = right.column;
                        let column1 = left.column;

                        match self.clip_to_used_area(left.sheet, row1, column1, row2, column2) {
                            Ok((r, c)) => {
                                row2 = r;
                                column2 = c;
                            }
                            Err(message) => {
                                return CalcResult::new_error(Error::ERROR, cell, message)
                            }
                        }
                        let left = CellReferenceIndex {
                            sheet: left.sheet,
                            column: column1,
                            row: row1,
                        };
                        let right = CellReferenceIndex {
                            sheet: left.sheet,
                            column: column2,
                            row: row2,
                        };
                        match search_mode {
                            SearchMode::StartAtFirstItem | SearchMode::StartAtLastItem => {
                                let array = &self.prepare_array(&left, &right, is_row_vector);
                                match linear_search(&lookup_value, array, search_mode, match_mode) {
                                    Some(index) => {
                                        let row_index =
                                            if is_row_vector { index as i32 } else { 0 };
                                        let column_index =
                                            if is_row_vector { 0 } else { index as i32 };
                                        self.evaluate_cell(CellReferenceIndex {
                                            sheet: result_left.sheet,
                                            row: result_left.row + row_index,
                                            column: result_left.column + column_index,
                                        })
                                    }
                                    None => if_not_found,
                                }
                            }
                            SearchMode::BinarySearchAscending
                            | SearchMode::BinarySearchDescending => {
                                let index = if match_mode == MatchMode::ExactMatchLarger {
                                    if search_mode == SearchMode::BinarySearchAscending {
                                        binary_search_or_greater(
                                            &lookup_value,
                                            &self.prepare_array(&left, &right, is_row_vector),
                                        )
                                    } else {
                                        binary_search_descending_or_greater(
                                            &lookup_value,
                                            &self.prepare_array(&left, &right, is_row_vector),
                                        )
                                    }
                                } else if search_mode == SearchMode::BinarySearchAscending {
                                    binary_search_or_smaller(
                                        &lookup_value,
                                        &self.prepare_array(&left, &right, is_row_vector),
                                    )
                                } else {
                                    binary_search_descending_or_smaller(
                                        &lookup_value,
                                        &self.prepare_array(&left, &right, is_row_vector),
                                    )
                                };
                                match index {
                                    None => if_not_found,
                                    Some(l) => {
                                        let row =
                                            result_left.row + if is_row_vector { l } else { 0 };
                                        let column =
                                            result_left.column + if is_row_vector { 0 } else { l };
                                        if match_mode == MatchMode::ExactMatch {
                                            let value = self.evaluate_cell(CellReferenceIndex {
                                                sheet: left.sheet,
                                                row: left.row + if is_row_vector { l } else { 0 },
                                                column: left.column
                                                    + if is_row_vector { 0 } else { l },
                                            });
                                            if compare_values(&value, &lookup_value) == 0 {
                                                self.evaluate_cell(CellReferenceIndex {
                                                    sheet: result_left.sheet,
                                                    row,
                                                    column,
                                                })
                                            } else {
                                                if_not_found
                                            }
                                        } else if match_mode == MatchMode::ExactMatchSmaller
                                            || match_mode == MatchMode::ExactMatchLarger
                                        {
                                            self.evaluate_cell(CellReferenceIndex {
                                                sheet: result_left.sheet,
                                                row,
                                                column,
                                            })
                                        } else {
                                            CalcResult::Error {
                                                error: Error::VALUE,
                                                origin: cell,
                                                message: "Cannot use wildcard in binary search"
                                                    .to_string(),
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                    error @ CalcResult::Error { .. } => error,
                    _ => CalcResult::Error {
                        error: Error::VALUE,
                        origin: cell,
                        message: "Range expected".to_string(),
                    },
                }
            }
            error @ CalcResult::Error { .. } => error,
            _ => CalcResult::Error {
                error: Error::NA,
                origin: cell,
                message: "Range expected".to_string(),
            },
        }
    }
}
