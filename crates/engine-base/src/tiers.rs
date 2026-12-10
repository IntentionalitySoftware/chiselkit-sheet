#![cfg_attr(feature = "tier3_full", allow(dead_code))]

//! Capability tiers (Milestone 5 spike). Not an upstream file.
//!
//! The tier lists (`tier0!`..`tier2!`, everything else is tier 3) are the
//! single declarative table. Below `tier3_full`, the one line added to
//! `evaluate_function` (`tier_dispatch!`) returns through `Model::tier_dispatch`,
//! an out-of-line match over the installed tiers' functions; the upstream
//! dispatch `match` is then dead and LTO drops every implementation only it
//! reaches. Excluded functions go to the one cold stub,
//! `capability_not_installed`. Under `tier3_full` the macro expands to nothing.

use crate::calc_result::CalcResult;
use crate::expressions::token::Error;
use crate::expressions::types::CellReferenceIndex;
use crate::functions::Function;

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

#[allow(unused_imports)]
pub(crate) use {tier0, tier1, tier2};

/// True in every build below `tier3_full`. A constant, so in the full build
/// the branch in `evaluate_function` folds away and in a tier build the
/// upstream dispatch `match` after it is dead and LTO drops it with every
/// implementation only it reaches.
pub(crate) const GATED: bool = !cfg!(feature = "tier3_full");

/// The tier gate. Used as the first statement of
/// `evaluate_function`: `crate::tiers::tier_dispatch!(self, kind, args, cell);`
#[cfg(feature = "tier3_full")]
macro_rules! tier_dispatch {
    ($($t:tt)*) => {};
}
#[cfg(not(feature = "tier3_full"))]
macro_rules! tier_dispatch {
    ($s:ident, $kind:expr, $args:expr, $cell:expr) => {
        if $crate::tiers::GATED {
            return $s.tier_dispatch($kind, $args, $cell);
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

/// Option B4: the tier's dispatch table, kept out of line so the frames of
/// the recursive evaluator functions it is called from do not grow.
#[cfg(not(feature = "tier3_full"))]
impl crate::model::Model<'_> {
    #[inline(never)]
    pub(crate) fn tier_dispatch(
        &mut self,
        kind: &Function,
        args: &[crate::expressions::parser::Node],
        cell: CellReferenceIndex,
    ) -> CalcResult {
        match kind {
            Function::Sum => self.fn_sum(args, cell),
            Function::Average => self.fn_average(args, cell),
            Function::Min => self.fn_min(args, cell),
            Function::Max => self.fn_max(args, cell),
            Function::If => self.fn_if(args, cell),
            Function::Round => self.fn_round(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Xlookup => self.fn_xlookup(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Index => self.fn_index(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Match => self.fn_match(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Sumifs => self.fn_sumifs(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Countifs => self.fn_countifs(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Filter => self.fn_filter(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Sort => self.fn_sort(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Unique => self.fn_unique(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Sumif => self.fn_sumif(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Countif => self.fn_countif(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Count => self.fn_count(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Counta => self.fn_counta(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Averageif => self.fn_averageif(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Averageifs => self.fn_averageifs(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Vlookup => self.fn_vlookup(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Hlookup => self.fn_hlookup(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::And => self.fn_and(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Or => self.fn_or(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Not => self.fn_not(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Iferror => self.fn_iferror(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Abs => self.fn_abs(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Len => self.fn_len(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Left => self.fn_left(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Right => self.fn_right(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Mid => self.fn_mid(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Upper => self.fn_upper(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Lower => self.fn_lower(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Trim => self.fn_trim(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Concat => self.fn_concat(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Concatenate => self.fn_concatenate(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Text => self.fn_text(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Find => self.fn_find(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Search => self.fn_search(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Substitute => self.fn_substitute(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Value => self.fn_value(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Date => self.fn_date(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Day => self.fn_day(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Month => self.fn_month(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Year => self.fn_year(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Today => self.fn_today(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Now => self.fn_now(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Edate => self.fn_edate(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Eomonth => self.fn_eomonth(args, cell),
            #[cfg(feature = "tier1_table")]
            Function::Weekday => self.fn_weekday(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Npv => self.fn_npv(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Irr => self.fn_irr(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Xirr => self.fn_xirr(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Pmt => self.fn_pmt(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Pv => self.fn_pv(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Fv => self.fn_fv(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Let => self.fn_let(args, cell),
            #[cfg(feature = "tier2_finance")]
            Function::Lambda => self.fn_lambda(args, cell),
            _ => capability_not_installed(kind, cell),
        }
    }
}
