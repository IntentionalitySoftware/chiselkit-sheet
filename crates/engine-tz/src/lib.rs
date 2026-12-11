//! The `chrono_tz` surface engine-base's `tz/os_tz.rs` uses: `Tz` (parse and
//! `TimeZone`) and `TZ_VARIANTS`.
//!
//! Pristine IronCalc on wasm32 validates zone names with `Intl.DateTimeFormat`,
//! which accepts any ASCII case. The import-free wasm build keeps that
//! acceptance with the embedded database instead; native stays exact-case
//! like pristine native.

use std::fmt;
use std::str::FromStr;

use chrono::{FixedOffset, LocalResult, NaiveDate, NaiveDateTime, Offset, TimeZone};

pub use chrono_tz::TZ_VARIANTS;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Tz(chrono_tz::Tz);

impl Tz {
    pub fn name(self) -> &'static str {
        self.0.name()
    }
}

impl FromStr for Tz {
    type Err = chrono_tz::ParseError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s.parse::<chrono_tz::Tz>() {
            Ok(tz) => Ok(Tz(tz)),
            Err(err) if cfg!(target_arch = "wasm32") => TZ_VARIANTS
                .iter()
                .find(|tz| tz.name().eq_ignore_ascii_case(s))
                .map(|&tz| Tz(tz))
                .ok_or(err),
            Err(err) => Err(err),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub struct TzOffset(chrono_tz::Tz, FixedOffset);

impl fmt::Debug for TzOffset {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Debug::fmt(&self.1, f)
    }
}

impl Offset for TzOffset {
    fn fix(&self) -> FixedOffset {
        self.1
    }
}

impl Tz {
    fn wrap(self, result: LocalResult<chrono_tz::TzOffset>) -> LocalResult<TzOffset> {
        result.map(|offset| TzOffset(self.0, offset.fix()))
    }
}

impl TimeZone for Tz {
    type Offset = TzOffset;

    fn from_offset(offset: &TzOffset) -> Self {
        Tz(offset.0)
    }

    fn offset_from_local_date(&self, local: &NaiveDate) -> LocalResult<TzOffset> {
        self.wrap(self.0.offset_from_local_date(local))
    }

    fn offset_from_local_datetime(&self, local: &NaiveDateTime) -> LocalResult<TzOffset> {
        self.wrap(self.0.offset_from_local_datetime(local))
    }

    fn offset_from_utc_date(&self, utc: &NaiveDate) -> TzOffset {
        TzOffset(self.0, self.0.offset_from_utc_date(utc).fix())
    }

    fn offset_from_utc_datetime(&self, utc: &NaiveDateTime) -> TzOffset {
        TzOffset(self.0, self.0.offset_from_utc_datetime(utc).fix())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_names_parse_on_every_target() {
        assert_eq!("Asia/Kolkata".parse::<Tz>().unwrap().name(), "Asia/Kolkata");
        assert!("Nowhere/Else".parse::<Tz>().is_err());
    }

    #[test]
    fn folded_names_parse_only_on_wasm() {
        assert_eq!("asia/kolkata".parse::<Tz>().is_ok(), cfg!(target_arch = "wasm32"));
    }

    #[test]
    fn offsets_match_chrono_tz() {
        let tz: Tz = "Australia/Lord_Howe".parse().unwrap();
        let utc = chrono::DateTime::from_timestamp(1712345678, 0).unwrap();
        let ours = utc.with_timezone(&tz).naive_local();
        let theirs = utc.with_timezone(&chrono_tz::Australia::Lord_Howe).naive_local();
        assert_eq!(ours, theirs);
    }
}
