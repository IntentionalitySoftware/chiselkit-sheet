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
#[allow(unused_imports)]
pub(crate) use {tier0, tier1, tier2, tier_gate};

/// True in every build below `tier3_full`. A constant, so in the full build
/// the branch in `evaluate_function` folds away and in a tier build the
/// upstream dispatch `match` after it is dead and LTO drops it with every
/// implementation only it reaches.
pub(crate) const GATED: bool = !cfg!(feature = "tier3_full");

/// Option B3: a tier's own dispatch table. Used as the first statement of
/// `evaluate_function`: `crate::tiers::tier_dispatch!(self, kind, args, cell);`
#[cfg(feature = "tier3_full")]
macro_rules! tier_dispatch {
    ($($t:tt)*) => {};
}
#[cfg(not(feature = "tier3_full"))]
macro_rules! tier_dispatch {
    ($s:ident, $kind:expr, $args:expr, $cell:expr) => {
        if $crate::tiers::GATED {
            return match $kind {
            $crate::functions::Function::Sum => $s.fn_sum($args, $cell),
            $crate::functions::Function::Average => $s.fn_average($args, $cell),
            $crate::functions::Function::Min => $s.fn_min($args, $cell),
            $crate::functions::Function::Max => $s.fn_max($args, $cell),
            $crate::functions::Function::If => $s.fn_if($args, $cell),
            $crate::functions::Function::Round => $s.fn_round($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Xlookup => $s.fn_xlookup($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Index => $s.fn_index($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Match => $s.fn_match($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Sumifs => $s.fn_sumifs($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Countifs => $s.fn_countifs($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Filter => $s.fn_filter($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Sort => $s.fn_sort($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Unique => $s.fn_unique($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Sumif => $s.fn_sumif($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Countif => $s.fn_countif($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Count => $s.fn_count($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Counta => $s.fn_counta($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Averageif => $s.fn_averageif($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Averageifs => $s.fn_averageifs($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Vlookup => $s.fn_vlookup($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Hlookup => $s.fn_hlookup($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::And => $s.fn_and($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Or => $s.fn_or($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Not => $s.fn_not($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Iferror => $s.fn_iferror($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Abs => $s.fn_abs($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Len => $s.fn_len($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Left => $s.fn_left($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Right => $s.fn_right($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Mid => $s.fn_mid($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Upper => $s.fn_upper($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Lower => $s.fn_lower($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Trim => $s.fn_trim($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Concat => $s.fn_concat($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Concatenate => $s.fn_concatenate($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Text => $s.fn_text($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Find => $s.fn_find($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Search => $s.fn_search($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Substitute => $s.fn_substitute($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Value => $s.fn_value($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Date => $s.fn_date($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Day => $s.fn_day($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Month => $s.fn_month($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Year => $s.fn_year($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Today => $s.fn_today($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Now => $s.fn_now($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Edate => $s.fn_edate($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Eomonth => $s.fn_eomonth($args, $cell),
            #[cfg(feature = "tier1_table")]
            $crate::functions::Function::Weekday => $s.fn_weekday($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Npv => $s.fn_npv($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Irr => $s.fn_irr($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Xirr => $s.fn_xirr($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Pmt => $s.fn_pmt($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Pv => $s.fn_pv($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Fv => $s.fn_fv($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Let => $s.fn_let($args, $cell),
            #[cfg(feature = "tier2_finance")]
            $crate::functions::Function::Lambda => $s.fn_lambda($args, $cell),
                _ => $crate::tiers::capability_not_installed($kind, $cell),
            };
        }
    };
}
pub(crate) use tier_dispatch;


#[cold]
#[inline(never)]
pub(crate) fn capability_not_installed(kind: &Function, cell: CellReferenceIndex) -> CalcResult {
    CalcResult::Error {
        error: Error::NIMPL,
        origin: cell,
        message: format!("CapabilityNotInstalled:tier{}", required_tier(kind)),
    }
}
