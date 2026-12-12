//! The `chrono_tz` surface engine-base's `tz/os_tz.rs` uses: `Tz` (parse and
//! `TimeZone`) and `TZ_VARIANTS`.
//!
//! Natively a zone name means what it means to pristine native IronCalc:
//! an exact-case IANA name of chrono-tz 0.10's database.
//!
//! Pristine IronCalc on wasm32 resolves the name with `Intl.DateTimeFormat`
//! instead, that is with ICU. The import-free wasm build accepts exactly what
//! that accepts, from embedded data and with no host call (`icu`), and gives
//! it the offsets of `engine-tzdata`, the IANA release that ICU embeds
//! (`WASM_IANA_TZDB_VERSION`):
//!
//! * every IANA name in any ASCII case;
//! * ICU's legacy IDs: the Java three-letter aliases (`PST`, `IST`, ...), two
//!   links IANA has since removed, and the `SystemV/*` zones;
//! * a UTC offset `±HH`, `±HHMM` or `±HH:MM` up to 23:59, with an ASCII or
//!   Unicode minus sign.

use std::fmt;
use std::str::FromStr;

use chrono::{
    Datelike, Duration, FixedOffset, LocalResult, NaiveDate, NaiveDateTime, NaiveTime, Offset,
    TimeZone,
};

#[cfg(not(target_arch = "wasm32"))]
pub use chrono_tz::TZ_VARIANTS;
#[cfg(target_arch = "wasm32")]
pub use engine_tzdata::TZ_VARIANTS;

/// The IANA tzdb release of the zone data wasm32 builds embed, read from the
/// `tz/NEWS` that data is generated from.
pub const WASM_IANA_TZDB_VERSION: &str = engine_tzdata::IANA_TZDB_VERSION;

#[cfg_attr(not(target_arch = "wasm32"), allow(dead_code))]
mod icu;

/// A time zone: an IANA zone, or (on wasm32) one of ICU's own.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Tz(Zone);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Zone {
    /// An IANA zone of chrono-tz 0.10, as pristine native IronCalc reads it.
    #[cfg(not(target_arch = "wasm32"))]
    Native(chrono_tz::Tz),
    /// An IANA zone of the release ICU embeds.
    Iana(engine_tzdata::Tz),
    /// A UTC offset in seconds.
    Fixed(i32),
    /// A `SystemV/*` zone: its standard offset in seconds, and whether it
    /// observes the System V daylight saving rules.
    SystemV { standard: i32, daylight: bool },
}

/// The error of a name that is not a time zone.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ParseError(String);

impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "unknown time zone: {}", self.0)
    }
}

impl std::error::Error for ParseError {}

impl FromStr for Tz {
    type Err = ParseError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        #[cfg(target_arch = "wasm32")]
        let zone = icu::resolve(s);
        #[cfg(not(target_arch = "wasm32"))]
        let zone = s.parse::<chrono_tz::Tz>().ok().map(Zone::Native);
        zone.map(Tz).ok_or_else(|| ParseError(s.to_string()))
    }
}

impl Tz {
    /// The offset from UTC at the instant `utc`.
    fn offset_at(self, utc: &NaiveDateTime) -> FixedOffset {
        let seconds = match self.0 {
            #[cfg(not(target_arch = "wasm32"))]
            Zone::Native(tz) => return tz.offset_from_utc_datetime(utc).fix(),
            Zone::Iana(tz) => return tz.offset_from_utc_datetime(utc).fix(),
            Zone::Fixed(seconds) => seconds,
            Zone::SystemV { standard, daylight } => {
                let summer = daylight && system_v_daylight(standard, utc);
                standard + if summer { 3600 } else { 0 }
            }
        };
        FixedOffset::east_opt(seconds).unwrap_or(FixedOffset::east_opt(0).unwrap())
    }
}

/// Whether the System V daylight saving rules ICU applies to its
/// `SystemV/*DT` zones are in effect at `utc` in a zone `standard` seconds
/// east of UTC: from 1902, the last Sunday of April at 02:00 standard time to
/// the last Sunday of October at 02:00 daylight time, except 6 January to the
/// last Sunday of November in 1974 and 23 February to the last Sunday of
/// October in 1975.
fn system_v_daylight(standard: i32, utc: &NaiveDateTime) -> bool {
    let local = *utc + Duration::seconds(standard as i64);
    let year = local.year();
    if year < 1902 {
        return false;
    }
    let last_sunday = |month: u32| -> NaiveDate {
        let next = match month {
            12 => NaiveDate::from_ymd_opt(year + 1, 1, 1),
            _ => NaiveDate::from_ymd_opt(year, month + 1, 1),
        };
        let last = next.and_then(|d| d.pred_opt()).unwrap_or_default();
        last - Duration::days(last.weekday().num_days_from_sunday() as i64)
    };
    let date = |month, day| NaiveDate::from_ymd_opt(year, month, day).unwrap_or_default();
    let (start, end) = match year {
        1974 => (date(1, 6), last_sunday(11)),
        1975 => (date(2, 23), last_sunday(10)),
        _ => (last_sunday(4), last_sunday(10)),
    };
    let two = NaiveTime::from_hms_opt(2, 0, 0).unwrap_or_default();
    // Both at 02:00 local: standard time at the start, daylight time (01:00
    // standard) at the end.
    local >= start.and_time(two) && local < end.and_time(two) - Duration::hours(1)
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub struct TzOffset(Tz, FixedOffset);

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

impl TimeZone for Tz {
    type Offset = TzOffset;

    fn from_offset(offset: &TzOffset) -> Self {
        offset.0
    }

    fn offset_from_local_date(&self, local: &NaiveDate) -> LocalResult<TzOffset> {
        match self.0 {
            #[cfg(not(target_arch = "wasm32"))]
            Zone::Native(tz) => tz
                .offset_from_local_date(local)
                .map(|offset| TzOffset(*self, offset.fix())),
            Zone::Iana(tz) => tz
                .offset_from_local_date(local)
                .map(|offset| TzOffset(*self, offset.fix())),
            _ => self.offset_from_local_datetime(&local.and_time(NaiveTime::MIN)),
        }
    }

    fn offset_from_local_datetime(&self, local: &NaiveDateTime) -> LocalResult<TzOffset> {
        match self.0 {
            #[cfg(not(target_arch = "wasm32"))]
            Zone::Native(tz) => {
                return tz
                    .offset_from_local_datetime(local)
                    .map(|offset| TzOffset(*self, offset.fix()))
            }
            Zone::Iana(tz) => {
                return tz
                    .offset_from_local_datetime(local)
                    .map(|offset| TzOffset(*self, offset.fix()))
            }
            _ => {}
        }
        // The offsets that map some instant to this local time.
        let mut found: Vec<FixedOffset> = Vec::new();
        for guess in [0, 3600] {
            let offset = self.offset_at(local).local_minus_utc() - guess;
            let utc = *local - Duration::seconds(offset as i64);
            let actual = self.offset_at(&utc);
            if actual.local_minus_utc() == offset && !found.contains(&actual) {
                found.push(actual);
            }
        }
        match found[..] {
            [one] => LocalResult::Single(TzOffset(*self, one)),
            [a, b] => LocalResult::Ambiguous(TzOffset(*self, a), TzOffset(*self, b)),
            _ => LocalResult::None,
        }
    }

    fn offset_from_utc_date(&self, utc: &NaiveDate) -> TzOffset {
        self.offset_from_utc_datetime(&utc.and_time(NaiveTime::MIN))
    }

    fn offset_from_utc_datetime(&self, utc: &NaiveDateTime) -> TzOffset {
        TzOffset(*self, self.offset_at(utc))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn offset(zone: Zone, seconds: i64) -> i32 {
        let utc = chrono::DateTime::from_timestamp(seconds, 0).unwrap();
        utc.with_timezone(&Tz(zone))
            .offset()
            .fix()
            .local_minus_utc()
    }

    #[test]
    fn exact_names_parse_on_every_target() {
        assert!("Asia/Kolkata".parse::<Tz>().is_ok());
        assert!("Nowhere/Else".parse::<Tz>().is_err());
    }

    #[test]
    fn icu_spellings_parse_only_on_wasm() {
        for name in [
            "asia/kolkata",
            "PST",
            "+05:30",
            "US/Pacific-New",
            "SystemV/EST5EDT",
        ] {
            assert_eq!(
                name.parse::<Tz>().is_ok(),
                cfg!(target_arch = "wasm32"),
                "{name}"
            );
        }
    }

    #[cfg(not(target_arch = "wasm32"))]
    #[test]
    fn offsets_match_chrono_tz() {
        let tz: Tz = "Australia/Lord_Howe".parse().unwrap();
        let utc = chrono::DateTime::from_timestamp(1712345678, 0).unwrap();
        let ours = utc.with_timezone(&tz).naive_local();
        let theirs = utc
            .with_timezone(&chrono_tz::Australia::Lord_Howe)
            .naive_local();
        assert_eq!(ours, theirs);
    }

    #[test]
    fn wasm_zones_use_the_release_icu_embeds() {
        assert_eq!(WASM_IANA_TZDB_VERSION, "2026e");
        // 2026-12-01T07:30:00Z: 00:30 on 1 December in Vancouver under 2026e
        // (Node 24.22.3, ICU 78.3), 23:30 on 30 November under 2025b.
        let vancouver = icu::resolve("America/Vancouver").unwrap();
        assert_eq!(offset(vancouver, 1_796_110_200), -7 * 3600);
        #[cfg(not(target_arch = "wasm32"))]
        assert_eq!(
            offset(Zone::Native(chrono_tz::America::Vancouver), 1_796_110_200),
            -8 * 3600
        );
    }

    #[test]
    fn icu_names_resolve_like_intl() {
        let at = |name: &str, seconds: i64| offset(icu::resolve(name).expect(name), seconds);
        // 2024-03-31T01:00:00Z, the M5 red-team clock (Node 24.22.3, ICU 78.3).
        assert_eq!(at("PST", 1711846800), -7 * 3600);
        assert_eq!(at("pSt", 1711846800), -7 * 3600);
        assert_eq!(at("IST", 1711846800), 19800);
        assert_eq!(at("america/LOS_angeles", 1711846800), -7 * 3600);
        assert_eq!(at("Canada/East-Saskatchewan", 1711846800), -6 * 3600);
        assert_eq!(at("+05:30", 1711846800), 19800);
        assert_eq!(at("+0530", 0), 19800);
        assert_eq!(at("+05", 0), 18000);
        assert_eq!(at("\u{2212}05:00", 0), -18000);
        assert_eq!(at("-00:00", 0), 0);
        assert_eq!(at("+23:59", 0), 86340);
        assert_eq!(at("-23:59", 0), -86340);
        for bad in [
            "+24:00",
            "+5",
            "+1",
            "+123",
            "+12345",
            "+05:3",
            "+05:",
            "+05:60",
            "+0560",
            "+-05",
            "05:00",
            "+05:30:00",
            "UTC+5",
            "GMT+5",
            " UTC",
            "UTC ",
            "Z",
            "Etc/Unknown",
            "Etc/GMT+14",
            "EST5",
            "",
        ] {
            assert!(icu::resolve(bad).is_none(), "{bad:?}");
        }
    }

    #[test]
    fn system_v_zones_follow_icu() {
        let at = |name: &str, seconds: i64| offset(icu::resolve(name).expect(name), seconds);
        // Transitions measured with Intl on Node 24.22.3.
        assert_eq!(at("SystemV/EST5EDT", -2_145_916_800), -18000); // 1902-01-01
        assert_eq!(at("SystemV/EST5EDT", -2_135_869_200 - 1), -18000);
        assert_eq!(at("SystemV/EST5EDT", -2_135_869_200), -14400); // 1902-04-27T07Z
        assert_eq!(at("SystemV/EST5EDT", 126_687_600 - 1), -18000);
        assert_eq!(at("SystemV/EST5EDT", 126_687_600), -14400); // 1974-01-06T07Z
        assert_eq!(at("SystemV/EST5EDT", 154_504_800 - 1), -14400);
        assert_eq!(at("SystemV/EST5EDT", 154_504_800), -18000); // 1974-11-24T06Z
        assert_eq!(at("SystemV/EST5EDT", 1_792_908_000 - 1), -14400);
        assert_eq!(at("SystemV/EST5EDT", 1_792_908_000), -18000); // 2026-10-25T06Z
        assert_eq!(at("SystemV/EST5", 1_711_846_800), -18000);
        assert_eq!(at("systemv/hst10", 1_711_846_800), -36000);
        assert_eq!(at("SystemV/YST9YDT", 1_711_846_800), -9 * 3600);
    }
}
