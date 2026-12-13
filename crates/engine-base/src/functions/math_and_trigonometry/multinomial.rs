use crate::{
    calc_result::CalcResult,
    expressions::{
        parser::{ArrayNode, Node},
        token::Error,
        types::CellReferenceIndex,
    },
    model::Model,
};
use statrs::function::gamma::ln_gamma;

/// ln(n!), summed term by term while that is quick, then from ln Γ(n + 1).
fn log_factorial(n: u64) -> f64 {
    if n <= LOG_FACTORIAL_TERMS {
        (1..=n).map(|i| (i as f64).ln()).sum()
    } else {
        ln_gamma(n as f64 + 1.0)
    }
}

const LOG_FACTORIAL_TERMS: u64 = 1_000;
const MAX_EXACT_INTEGER: u64 = 1 << 53;

/// The multinomial coefficient in integers, or `None` if it overflows 128 bits.
fn exact_multinomial(values: &[u64]) -> Option<u128> {
    let mut result: u128 = 1;
    let mut sum: u128 = 0;
    for &v in values {
        let v = v as u128;
        sum = sum.checked_add(v)?;
        // C(sum, v) along its shorter side; each partial product is itself a
        // binomial coefficient, so the division is exact
        let k = v.min(sum - v);
        let mut binomial: u128 = 1;
        for i in 1..=k {
            binomial = binomial.checked_mul(sum - k + i)? / i;
        }
        result = result.checked_mul(binomial)?;
    }
    Some(result)
}

impl<'a> Model<'a> {
    // ── MULTINOMIAL ───────────────────────────────────────────────────────────

    /// `=MULTINOMIAL(number1, [number2], ...)`
    ///
    /// Returns `(n1 + n2 + ... + nk)! / (n1! * n2! * ... * nk!)`.
    /// All arguments must be non-negative integers (or numbers truncated to int).
    #[cfg_attr(all(target_arch = "wasm32", feature = "tier3_full"), inline(never))]
    pub(crate) fn fn_multinomial(&mut self, args: &[Node], cell: CellReferenceIndex) -> CalcResult {
        if args.is_empty() {
            return CalcResult::new_args_number_error(cell);
        }

        let mut values: Vec<u64> = Vec::new();

        for arg in args {
            match self.evaluate_node_in_context(arg, cell) {
                CalcResult::Number(v) => {
                    if v < 0.0 {
                        return CalcResult::new_error(
                            Error::NUM,
                            cell,
                            "MULTINOMIAL requires non-negative values".to_string(),
                        );
                    }
                    values.push(v.trunc() as u64);
                }
                CalcResult::Range { left, right } => {
                    if left.sheet != right.sheet {
                        return CalcResult::new_error(
                            Error::VALUE,
                            cell,
                            "Ranges are in different sheets".to_string(),
                        );
                    }
                    for row in left.row..=right.row {
                        for column in left.column..=right.column {
                            match self.evaluate_cell(
                                crate::expressions::types::CellReferenceIndex {
                                    sheet: left.sheet,
                                    row,
                                    column,
                                },
                            ) {
                                CalcResult::Number(v) => {
                                    if v < 0.0 {
                                        return CalcResult::new_error(
                                            Error::NUM,
                                            cell,
                                            "MULTINOMIAL requires non-negative values".to_string(),
                                        );
                                    }
                                    values.push(v.trunc() as u64);
                                }
                                CalcResult::EmptyCell | CalcResult::EmptyArg => values.push(0),
                                err @ CalcResult::Error { .. } => return err,
                                _ => {
                                    return CalcResult::new_error(
                                        Error::VALUE,
                                        cell,
                                        "MULTINOMIAL requires numeric values".to_string(),
                                    )
                                }
                            }
                        }
                    }
                }
                CalcResult::Array(arr) => {
                    for row in arr {
                        for node in row {
                            match node {
                                ArrayNode::Number(v) => {
                                    if v < 0.0 {
                                        return CalcResult::new_error(
                                            Error::NUM,
                                            cell,
                                            "MULTINOMIAL requires non-negative values".to_string(),
                                        );
                                    }
                                    values.push(v.trunc() as u64);
                                }
                                ArrayNode::Empty => values.push(0),
                                ArrayNode::Error(e) => {
                                    return CalcResult::Error {
                                        error: e,
                                        origin: cell,
                                        message: String::new(),
                                    }
                                }
                                _ => {
                                    return CalcResult::new_error(
                                        Error::VALUE,
                                        cell,
                                        "MULTINOMIAL requires numeric values".to_string(),
                                    )
                                }
                            }
                        }
                    }
                }
                CalcResult::EmptyCell | CalcResult::EmptyArg => values.push(0),
                err @ CalcResult::Error { .. } => return err,
                _ => {
                    return CalcResult::new_error(
                        Error::VALUE,
                        cell,
                        "MULTINOMIAL requires numeric values".to_string(),
                    )
                }
            }
        }

        // Past 2^53 a double is no longer an integer count (and 1E308
        // saturates the conversion): no factorial of it is finite
        if values.iter().any(|&v| v > MAX_EXACT_INTEGER) {
            return CalcResult::new_error(
                Error::NUM,
                cell,
                "MULTINOMIAL: result overflow".to_string(),
            );
        }
        // Like Excel, an integer that fits is exact: the product of the
        // binomial coefficients C(n1 + ... + ni, ni) in integers.
        if let Some(exact) = exact_multinomial(&values) {
            return CalcResult::Number(exact as f64);
        }
        // Compute (sum)! / (n1! * n2! * ... * nk!) using f64 to handle large values.
        // Use the log-factorial approach for numerical stability.
        let Some(sum) = values.iter().try_fold(0u64, |acc, &v| acc.checked_add(v)) else {
            return CalcResult::new_error(
                Error::NUM,
                cell,
                "MULTINOMIAL: result overflow".to_string(),
            );
        };
        let log_result = log_factorial(sum) - values.iter().map(|&v| log_factorial(v)).sum::<f64>();
        let result = log_result.exp();
        if !result.is_finite() {
            return CalcResult::new_error(
                Error::NUM,
                cell,
                "MULTINOMIAL: result overflow".to_string(),
            );
        }
        CalcResult::Number(result.round())
    }
}
