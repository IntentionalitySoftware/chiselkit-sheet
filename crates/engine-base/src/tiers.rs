#![cfg_attr(feature = "tier3_full", allow(dead_code))]

//! Capability tiers (Milestone 5 spike). Not an upstream file.
//!
//! `required_tier` is the single declarative table; `evaluate_function` asks
//! it once (only when `tier3_full` is off) and sends excluded functions to the
//! one cold stub below, so LTO can drop their implementations.

use crate::calc_result::CalcResult;
use crate::expressions::token::Error;
use crate::expressions::types::CellReferenceIndex;
use crate::functions::Function;

pub const INSTALLED_TIER: u8 = if cfg!(feature = "tier3_full") {
    3
} else if cfg!(feature = "tier2_finance") {
    2
} else if cfg!(feature = "tier1_table") {
    1
} else {
    0
};

macro_rules! tier0 {
    () => {
        $crate::functions::Function::Sum
            | $crate::functions::Function::Average
            | $crate::functions::Function::Min
            | $crate::functions::Function::Max
            | $crate::functions::Function::If
            | $crate::functions::Function::Round
    };
}

macro_rules! tier1 {
    () => {
        $crate::functions::Function::Xlookup
            | $crate::functions::Function::Index
            | $crate::functions::Function::Match
            | $crate::functions::Function::Sumifs
            | $crate::functions::Function::Countifs
            | $crate::functions::Function::Filter
            | $crate::functions::Function::Sort
            | $crate::functions::Function::Unique
            | $crate::functions::Function::Sumif
            | $crate::functions::Function::Countif
            | $crate::functions::Function::Count
            | $crate::functions::Function::Counta
            | $crate::functions::Function::Averageif
            | $crate::functions::Function::Averageifs
            | $crate::functions::Function::Vlookup
            | $crate::functions::Function::Hlookup
            | $crate::functions::Function::And
            | $crate::functions::Function::Or
            | $crate::functions::Function::Not
            | $crate::functions::Function::Iferror
            | $crate::functions::Function::Abs
            | $crate::functions::Function::Len
            | $crate::functions::Function::Left
            | $crate::functions::Function::Right
            | $crate::functions::Function::Mid
            | $crate::functions::Function::Upper
            | $crate::functions::Function::Lower
            | $crate::functions::Function::Trim
            | $crate::functions::Function::Concat
            | $crate::functions::Function::Concatenate
            | $crate::functions::Function::Text
            | $crate::functions::Function::Find
            | $crate::functions::Function::Search
            | $crate::functions::Function::Substitute
            | $crate::functions::Function::Value
            | $crate::functions::Function::Date
            | $crate::functions::Function::Day
            | $crate::functions::Function::Month
            | $crate::functions::Function::Year
            | $crate::functions::Function::Today
            | $crate::functions::Function::Now
            | $crate::functions::Function::Edate
            | $crate::functions::Function::Eomonth
            | $crate::functions::Function::Weekday
    };
}

macro_rules! tier2 {
    () => {
        $crate::functions::Function::Npv
            | $crate::functions::Function::Irr
            | $crate::functions::Function::Xirr
            | $crate::functions::Function::Pmt
            | $crate::functions::Function::Pv
            | $crate::functions::Function::Fv
            | $crate::functions::Function::Let
            | $crate::functions::Function::Lambda
    };
}

pub const fn required_tier(kind: &Function) -> u8 {
    match kind {
        tier0!() => 0,
        tier1!() => 1,
        tier2!() => 2,
        _ => 3,
    }
}

/// Expands to a `match` on the function kind that returns the stub for every
/// function above the installed tier. Being a switch on the same discriminant
/// as the dispatch `match`, LLVM folds it into the dispatch and drops the
/// excluded arms (and with them the implementations).
macro_rules! tier_gate {
    ($kind:expr, $cell:expr) => {
        match $kind {
            $crate::tiers::tier0!() => {}
            #[cfg(feature = "tier1_table")]
            $crate::tiers::tier1!() => {}
            #[cfg(feature = "tier2_finance")]
            $crate::tiers::tier2!() => {}
            _ => return $crate::tiers::capability_not_installed($kind, $cell),
        }
    };
}
pub(crate) use {tier0, tier1, tier2, tier_gate};

#[cold]
#[inline(never)]
pub(crate) fn capability_not_installed(kind: &Function, cell: CellReferenceIndex) -> CalcResult {
    CalcResult::Error {
        error: Error::NIMPL,
        origin: cell,
        message: format!("CapabilityNotInstalled:tier{}", required_tier(kind)),
    }
}
