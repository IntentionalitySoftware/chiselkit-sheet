//! Capability tiers at the API boundary (M5 spike).
//!
//! A batch that writes a formula calling a function above the installed tier
//! is rejected up front, before IronCalc sees it, with
//! `CapabilityNotInstalled { required_tier }`. Nothing in engine-base's
//! evaluation or recursion path is consulted or hooked: the scan uses
//! engine-base's public lexer and its public function-name lookup.

use engine_base::expressions::{lexer::util::get_tokens, token::TokenType};
use engine_base::language::get_language;

pub const TIERS: [&str; 4] = ["tier0_calc", "tier1_table", "tier2_finance", "tier3_full"];

pub const INSTALLED_TIER: u8 = if cfg!(feature = "tier3_full") {
    3
} else if cfg!(feature = "tier2_finance") {
    2
} else if cfg!(feature = "tier1_table") {
    1
} else {
    0
};

const TIER0: &[&str] = &["SUM", "AVERAGE", "MIN", "MAX", "IF", "ROUND"];
const TIER1: &[&str] = &[
    "XLOOKUP", "INDEX", "MATCH", "SUMIFS", "COUNTIFS", "FILTER", "SORT", "UNIQUE", "SUMIF",
    "COUNTIF", "COUNT", "COUNTA", "AVERAGEIF", "AVERAGEIFS", "VLOOKUP", "HLOOKUP", "AND", "OR",
    "NOT", "IFERROR", "ABS", "LEN", "LEFT", "RIGHT", "MID", "UPPER", "LOWER", "TRIM", "CONCAT",
    "CONCATENATE", "TEXT", "FIND", "SEARCH", "SUBSTITUTE", "VALUE", "DATE", "DAY", "MONTH",
    "YEAR", "TODAY", "NOW", "EDATE", "EOMONTH", "WEEKDAY",
];
const TIER2: &[&str] = &["NPV", "IRR", "XIRR", "PMT", "PV", "FV", "LET", "LAMBDA"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CapabilityNotInstalled {
    pub required_tier: u8,
    pub function: String,
    pub sheet_id: u32,
    pub row: i32,
    pub col: i32,
}

impl std::fmt::Display for CapabilityNotInstalled {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "CapabilityNotInstalled {{ required_tier: {} }}: {} at ({}, {}, {}); installed {}",
            TIERS[self.required_tier as usize],
            self.function,
            self.sheet_id,
            self.row,
            self.col,
            TIERS[INSTALLED_TIER as usize]
        )
    }
}

/// The tier a function name needs, or `None` when IronCalc does not know the
/// name (it stays `#NAME?`, exactly as upstream).
pub fn required_tier(name: &str) -> Option<u8> {
    let upper = name.to_uppercase();
    let bare = upper
        .trim_start_matches("_XLFN._XLWS.")
        .trim_start_matches("_XLFN.");
    if TIER0.contains(&bare) {
        Some(0)
    } else if TIER1.contains(&bare) {
        Some(1)
    } else if TIER2.contains(&bare) {
        Some(2)
    } else {
        let en = get_language("en").ok()?;
        en.functions.lookup(bare).map(|_| 3)
    }
}

/// The first call in `formula` (without its leading `=`) to a function above
/// the installed tier.
pub fn first_excluded(formula: &str) -> Option<(String, u8)> {
    let tokens = get_tokens(formula);
    tokens.windows(2).find_map(|w| match (&w[0].token, &w[1].token) {
        (TokenType::Ident(name), TokenType::LeftParenthesis) => required_tier(name)
            .filter(|tier| *tier > INSTALLED_TIER)
            .map(|tier| (name.to_uppercase(), tier)),
        _ => None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_names() {
        assert_eq!(required_tier("sum"), Some(0));
        assert_eq!(required_tier("_xlfn.XLOOKUP"), Some(1));
        assert_eq!(required_tier("NPV"), Some(2));
        assert_eq!(required_tier("BESSELJ"), Some(3));
        assert_eq!(required_tier("NOSUCHFN"), None);
    }

    #[test]
    fn scan_ignores_strings_and_unknown_names() {
        assert_eq!(first_excluded("\"NPV(\"&NOSUCHFN(1)"), None);
    }

    #[cfg(not(feature = "tier2_finance"))]
    #[test]
    fn excluded_function_rejects_the_batch_atomically() {
        use crate::{CellValue, Edit, Workbook};
        let set = |row, input: &str| Edit::Set { sheet_id: 1, row, col: 1, input: input.into() };
        let mut wb = Workbook::new().unwrap();
        let err = wb
            .apply_batch(vec![set(1, "5"), set(2, "=IFERROR(NPV(0.1,A1),0)")], 0, 0)
            .unwrap_err();
        assert!(err.starts_with("CapabilityNotInstalled { required_tier: tier2_finance }: NPV at (1, 2, 1)"), "{err}");
        assert_eq!(wb.cell_value(0, 1, 1).unwrap(), CellValue::Blank);
        let (diff, _) = wb.apply_batch(vec![set(1, "5"), set(2, "=NOSUCHFN(1)+SUM(A1)")], 0, 0).unwrap();
        assert_eq!(diff.tx_id, 1);
        assert_eq!(wb.cell_value(0, 2, 1).unwrap(), CellValue::Error("#NAME?".into()));
    }
}
