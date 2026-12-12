//! chrono-tz 0.10.4 (MIT OR Apache-2.0, see LICENSE) with its zone tables
//! generated at build time by chrono-tz-build 0.5.0 from the IANA tzdb
//! release in `tz/`, instead of from the release chrono-tz embeds.
//!
//! chrono-tz-build expands recurring rules only up to 2099. After a zone's
//! last expanded transition, a zone whose last line runs on rules to `max`
//! keeps following them (`final_rules`), as ICU's final rule does.
//!
//! `tz/` holds the release the ICU of the pristine wasm oracle's host embeds
//! (Node 24.22.3, ICU 78.3: `process.versions.tz`). `IANA_TZDB_VERSION`
//! is read from `tz/NEWS`.

#![cfg_attr(not(test), no_std)]

mod binary_search;
mod final_rules;
mod directory {
    #![allow(
        dead_code,
        non_camel_case_types,
        non_snake_case,
        non_upper_case_globals
    )]
    include!(concat!(env!("OUT_DIR"), "/directory.rs"));
}
mod timezone_impl;
mod timezones {
    #![allow(non_camel_case_types, clippy::unreadable_literal)]
    include!(concat!(env!("OUT_DIR"), "/timezones.rs"));
}

pub use crate::timezone_impl::{GapInfo, OffsetComponents, OffsetName, TzOffset};
pub use directory::*;
pub use timezones::ParseError;
pub use timezones::Tz;
pub use timezones::TZ_VARIANTS;
