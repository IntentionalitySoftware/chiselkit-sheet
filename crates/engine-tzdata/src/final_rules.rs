//! What a zone does after the last transition chrono-tz-build expands (in
//! 2099): it keeps following its final rules, the rules that run to `max`,
//! as ICU's `finalRule` and a TZif POSIX footer do.

use chrono::{DateTime, Datelike, Duration, NaiveDate};

use crate::timezone_impl::FixedTimespan;

pub(crate) struct Zone {
    /// Seconds east of UTC of the zone's standard time.
    standard: i32,
    /// Sorted by month, at most one a month.
    rules: &'static [Rule],
}

pub(crate) struct Rule {
    month: u32,
    day: Day,
    /// Seconds after local midnight, of `time_type` time.
    time: i64,
    time_type: TimeType,
    /// Seconds added to standard time from this change on.
    save: i32,
}

/// Weekdays count from Sunday = 0.
#[allow(dead_code)]
pub(crate) enum Day {
    Ordinal(u32),
    Last(u32),
    LastOnOrBefore(u32, u32),
    FirstOnOrAfter(u32, u32),
}

pub(crate) enum TimeType {
    Wall,
    Standard,
    Utc,
}

include!(concat!(env!("OUT_DIR"), "/final_rules.rs"));

pub(crate) fn zone(name: &str) -> Option<&'static Zone> {
    FINAL_RULES
        .binary_search_by(|(zone, _)| (*zone).cmp(name))
        .ok()
        .map(|i| &FINAL_RULES[i].1)
}

impl Day {
    fn date(&self, year: i32, month: u32) -> Option<NaiveDate> {
        let back = |date: NaiveDate, day: u32| {
            let behind = (7 + date.weekday().num_days_from_sunday() - day) % 7;
            date - Duration::days(behind as i64)
        };
        Some(match *self {
            Day::Ordinal(day) => NaiveDate::from_ymd_opt(year, month, day)?,
            Day::Last(day) => {
                let next = match month {
                    12 => NaiveDate::from_ymd_opt(year + 1, 1, 1)?,
                    _ => NaiveDate::from_ymd_opt(year, month + 1, 1)?,
                };
                back(next.pred_opt()?, day)
            }
            Day::LastOnOrBefore(day, n) => back(NaiveDate::from_ymd_opt(year, month, n)?, day),
            Day::FirstOnOrAfter(day, n) => {
                let date = NaiveDate::from_ymd_opt(year, month, n)?;
                let ahead = (7 + day - date.weekday().num_days_from_sunday()) % 7;
                date + Duration::days(ahead as i64)
            }
        })
    }
}

impl Zone {
    /// Seconds of daylight saving in effect at the Unix time `utc`: the
    /// last change at or before it, of the rules of its year and the year
    /// before, starting from the last change of the year before that.
    pub(crate) fn save_at(&self, utc: i64) -> Option<i32> {
        let year = DateTime::from_timestamp(utc, 0)?.year();
        let mut save = self.rules.last()?.save;
        let mut at = save;
        for year in [year - 1, year] {
            for rule in self.rules {
                let midnight = rule.day.date(year, rule.month)?.and_hms_opt(0, 0, 0)?;
                let local = midnight.and_utc().timestamp() + rule.time;
                let offset = match rule.time_type {
                    TimeType::Wall => self.standard + save,
                    TimeType::Standard => self.standard,
                    TimeType::Utc => 0,
                };
                if local - offset as i64 <= utc {
                    at = rule.save;
                }
                save = rule.save;
            }
        }
        Some(at)
    }

    /// The offset in effect at `utc`, as one of the zone's own timespans.
    pub(crate) fn span_at(
        &self,
        utc: i64,
        spans: &[(i64, FixedTimespan)],
    ) -> Option<FixedTimespan> {
        let save = self.save_at(utc)?;
        spans
            .iter()
            .rev()
            .map(|(_, span)| *span)
            .find(|span| span.utc_offset == self.standard && span.dst_offset == save)
    }

    /// The UTC offsets in seconds the final rules can give.
    pub(crate) fn offsets(&self) -> impl Iterator<Item = i32> + '_ {
        self.rules.iter().map(move |rule| self.standard + rule.save)
    }
}

#[cfg(test)]
mod tests {
    use chrono::{DateTime, Offset, TimeZone};

    use crate::timezone_impl::TimeSpans;
    use crate::TZ_VARIANTS;

    fn table_offset(tz: crate::Tz, utc: i64) -> i32 {
        let spans = tz.timespans();
        let mut span = spans.first;
        for (at, next) in spans.rest {
            if *at <= utc {
                span = *next;
            }
        }
        span.utc_offset + span.dst_offset
    }

    #[test]
    fn final_rules_reproduce_the_expanded_table() {
        let (start, end) = (3_944_678_400, 4_102_444_800); // 2095 to 2100
        let mut zones = 0;
        for tz in TZ_VARIANTS {
            let Some(zone) = super::zone(tz.name()) else {
                continue;
            };
            zones += 1;
            let spans = tz.timespans().rest;
            let mut instants: std::vec::Vec<i64> = (start..end).step_by(3600).collect();
            for (at, _) in spans.iter().filter(|(at, _)| (start..end).contains(at)) {
                instants.extend([*at - 1, *at]);
            }
            for utc in instants {
                let span = zone
                    .span_at(utc, spans)
                    .unwrap_or_else(|| panic!("{}", tz.name()));
                assert_eq!(
                    span.utc_offset + span.dst_offset,
                    table_offset(tz, utc),
                    "{} at {utc}",
                    tz.name()
                );
            }
        }
        assert!(zones > 150, "{zones}");
    }

    #[test]
    fn new_york_springs_forward_in_2100() {
        let tz = crate::America::New_York;
        let at = |utc: i64| {
            tz.offset_from_utc_datetime(&DateTime::from_timestamp(utc, 0).unwrap().naive_utc())
                .fix()
                .local_minus_utc()
        };
        // 2100-03-14T07:00:00Z, the second Sunday of March 2100 at 02:00 EST.
        assert_eq!(at(4_108_690_800 - 1), -5 * 3600);
        assert_eq!(at(4_108_690_800), -4 * 3600);
        assert_eq!(at(4_108_768_200), -4 * 3600);
        // 9999-07-01T00:00:00Z and 9999-12-31T12:00:00Z.
        assert_eq!(at(253_386_403_200), -4 * 3600);
        assert_eq!(at(253_402_257_600), -5 * 3600);
        let local = chrono::NaiveDate::from_ymd_opt(2100, 3, 14).unwrap();
        assert!(tz
            .from_local_datetime(&local.and_hms_opt(2, 30, 0).unwrap())
            .single()
            .is_none());
        let fall = chrono::NaiveDate::from_ymd_opt(2100, 11, 7)
            .unwrap()
            .and_hms_opt(1, 30, 0);
        assert!(matches!(
            tz.from_local_datetime(&fall.unwrap()),
            chrono::LocalResult::Ambiguous(a, b)
                if a.offset().fix().local_minus_utc() == -4 * 3600
                    && b.offset().fix().local_minus_utc() == -5 * 3600
        ));
    }
}
