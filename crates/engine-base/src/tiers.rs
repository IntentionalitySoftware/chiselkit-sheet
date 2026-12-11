//! Capability tiers. Not an upstream file: mechanical dispatch only.
//!
//! `build.rs` generates the tables from the workspace manifest `tiers.toml`.
//! In a build below `tier3_full` the one line inserted before the upstream
//! dispatch `match` (`tier_dispatch!`) returns through `Model::tier_dispatch`,
//! an out-of-line `match` over the installed functions only, so the upstream
//! `match` is dead and link-time optimization drops every implementation that
//! only it reaches. Anything else reaches the one cold stub. This is a
//! code-size mechanism: engine-core rejects a formula that calls a function
//! above the installed tier before IronCalc ever sees it. Under `tier3_full`,
//! and in the untiered build, the macro expands to nothing.

#![cfg_attr(
    not(all(feature = "tier0_calc", not(feature = "tier3_full"))),
    allow(dead_code, unused_imports, unused_macros)
)]

use crate::calc_result::CalcResult;
use crate::expressions::parser::Node;
use crate::expressions::token::Error;
use crate::expressions::types::CellReferenceIndex;
use crate::functions::Function;
use crate::model::Model;

/// `(name, function, tier)` for every function a lower tier installs.
pub(crate) const LOWER_TIERS: &[(&str, Function, u8)] =
    include!(concat!(env!("OUT_DIR"), "/tier_table.rs"));

#[cfg(not(all(feature = "tier0_calc", not(feature = "tier3_full"))))]
macro_rules! tier_dispatch {
    ($($t:tt)*) => {};
}

#[cfg(all(feature = "tier0_calc", not(feature = "tier3_full")))]
macro_rules! tier_dispatch {
    ($s:ident, $kind:expr, $args:expr, $cell:expr) => {
        if $crate::tiers::GATED {
            return $s.tier_dispatch($kind, $args, $cell);
        }
    };
}

pub(crate) use tier_dispatch;

/// True in a tier build below `tier3_full`: a constant, so the upstream
/// dispatch after the inserted line is dead code there.
pub(crate) const GATED: bool = cfg!(all(feature = "tier0_calc", not(feature = "tier3_full")));

#[cold]
#[inline(never)]
fn capability_not_installed(kind: &Function, cell: CellReferenceIndex) -> CalcResult {
    let tier = LOWER_TIERS
        .iter()
        .find(|(_, f, _)| f == kind)
        .map_or(3, |(_, _, t)| *t);
    CalcResult::Error {
        error: Error::NIMPL,
        origin: cell,
        message: format!("CapabilityNotInstalled:tier{tier}"),
    }
}

#[cfg(all(feature = "tier0_calc", not(feature = "tier3_full")))]
impl Model<'_> {
    #[inline(never)]
    pub(crate) fn tier_dispatch(
        &mut self,
        kind: &Function,
        args: &[Node],
        cell: CellReferenceIndex,
    ) -> CalcResult {
        include!(concat!(env!("OUT_DIR"), "/tier_dispatch.rs"))
    }
}

#[cfg(test)]
mod tests {
    use super::LOWER_TIERS;
    use crate::language::get_language;

    #[test]
    fn manifest_names_resolve_to_their_functions() {
        let functions = &get_language("en").unwrap().functions;
        for (name, function, _) in LOWER_TIERS {
            assert_eq!(functions.lookup(name).as_ref(), Some(function), "{name}");
        }
    }
}
