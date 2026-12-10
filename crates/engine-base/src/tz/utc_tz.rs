//! UTC-only timezone backend (Milestone 5 spike, not an upstream file).
//! Selected when the `tz_db` feature is off, so chrono-tz is not linked.
use crate::constants::EXCEL_DATE_BASE;

#[derive(Clone)]
pub(crate) struct Tz;

impl Tz {
    pub(crate) fn parse(s: &str) -> Result<Tz, String> {
        match s {
            "UTC" | "Etc/UTC" | "GMT" | "Etc/GMT" => Ok(Tz),
            _ => Err(format!("Invalid timezone: {s}")),
        }
    }
}

pub fn get_all_timezone_names() -> Vec<String> {
    vec!["UTC".to_string()]
}

pub(crate) fn excel_serial_for_now(_tz: &Tz) -> Option<f64> {
    use chrono::{DateTime, Datelike, Timelike};
    let seconds = crate::model::get_milliseconds_since_epoch() / 1000;
    DateTime::from_timestamp(seconds, 0).map(|dt| {
        let days = dt.num_days_from_ce() - EXCEL_DATE_BASE;
        let fraction = dt.num_seconds_from_midnight() as f64 / (60.0 * 60.0 * 24.0);
        days as f64 + fraction
    })
}
