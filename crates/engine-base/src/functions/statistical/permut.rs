use crate::expressions::types::CellReferenceIndex;
use crate::{
    calc_result::CalcResult, expressions::parser::Node, expressions::token::Error, model::Model,
};

impl<'a> Model<'a> {
    // PERMUT(number, number_chosen) = n! / (n-k)! = n*(n-1)*...*(n-k+1)
    #[cfg_attr(all(target_arch = "wasm32", feature = "tier3_full"), inline(never))]
    pub(crate) fn fn_permut(&mut self, args: &[Node], cell: CellReferenceIndex) -> CalcResult {
        if args.len() != 2 {
            return CalcResult::new_args_number_error(cell);
        }

        let n = match self.get_number(&args[0], cell) {
            Ok(v) => v.floor() as i64,
            Err(e) => return e,
        };

        let k = match self.get_number(&args[1], cell) {
            Ok(v) => v.floor() as i64,
            Err(e) => return e,
        };

        if n < 0 || k < 0 || k > n {
            return CalcResult::new_error(
                Error::NUM,
                cell,
                "PERMUT: requires 0 ≤ k ≤ n".to_string(),
            );
        }

        // n * (n-1) * ... * (n-k+1)
        let mut result = 1.0;
        for i in (n - k)..n {
            result *= (i + 1) as f64;
            // M9: every factor is at least 1, so the product stays infinite
            // (past about 1,000 factors it always is)
            if result.is_infinite() {
                return CalcResult::new_error(Error::NUM, cell, "Number out of range".to_string());
            }
        }
        CalcResult::Number(result)
    }

    // PERMUTATIONA(number, number_chosen) = n^k (permutations with repetition)
    #[cfg_attr(all(target_arch = "wasm32", feature = "tier3_full"), inline(never))]
    pub(crate) fn fn_permutationa(
        &mut self,
        args: &[Node],
        cell: CellReferenceIndex,
    ) -> CalcResult {
        if args.len() != 2 {
            return CalcResult::new_args_number_error(cell);
        }

        let n = match self.get_number(&args[0], cell) {
            Ok(v) => v.floor() as i64,
            Err(e) => return e,
        };

        let k = match self.get_number(&args[1], cell) {
            Ok(v) => v.floor() as i64,
            Err(e) => return e,
        };

        if n < 0 || k < 0 {
            return CalcResult::new_error(
                Error::NUM,
                cell,
                "PERMUTATIONA: requires n ≥ 0 and k ≥ 0".to_string(),
            );
        }

        let result = (n as f64).powf(k as f64);
        CalcResult::Number(result)
    }
}
