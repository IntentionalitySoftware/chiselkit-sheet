//! What `Intl.DateTimeFormat` accepts as a time zone in Node 24.22.3 (ICU
//! 78.3), the host of the pristine wasm oracle: IANA names in any ASCII case,
//! ICU's legacy IDs and UTC offsets. Measured by asking `Intl` for every ID
//! in ICU's zone table and for the offset spellings ECMA-402 defines.

use engine_tzdata::TZ_VARIANTS;

use super::Zone;

/// ICU IDs that are not IANA names, and the IANA zone ICU resolves each to.
const ALIASES: [(&str, &str); 27] = [
    ("ACT", "Australia/Darwin"),
    ("AET", "Australia/Sydney"),
    ("AGT", "America/Buenos_Aires"),
    ("ART", "Africa/Cairo"),
    ("AST", "America/Anchorage"),
    ("BET", "America/Sao_Paulo"),
    ("BST", "Asia/Dhaka"),
    ("CAT", "Africa/Maputo"),
    ("CNT", "America/St_Johns"),
    ("CST", "America/Chicago"),
    ("CTT", "Asia/Shanghai"),
    ("EAT", "Africa/Nairobi"),
    ("ECT", "Europe/Paris"),
    ("IET", "America/Indianapolis"),
    ("IST", "Asia/Calcutta"),
    ("JST", "Asia/Tokyo"),
    ("MIT", "Pacific/Apia"),
    ("NET", "Asia/Yerevan"),
    ("NST", "Pacific/Auckland"),
    ("PLT", "Asia/Karachi"),
    ("PNT", "America/Phoenix"),
    ("PRT", "America/Puerto_Rico"),
    ("PST", "America/Los_Angeles"),
    ("SST", "Pacific/Guadalcanal"),
    ("VST", "Asia/Saigon"),
    ("Canada/East-Saskatchewan", "America/Regina"),
    ("US/Pacific-New", "America/Los_Angeles"),
];

/// ICU's `SystemV/*` zones: name, hours east of UTC, daylight saving.
const SYSTEM_V: [(&str, i32, bool); 13] = [
    ("AST4", -4, false),
    ("AST4ADT", -4, true),
    ("CST6", -6, false),
    ("CST6CDT", -6, true),
    ("EST5", -5, false),
    ("EST5EDT", -5, true),
    ("HST10", -10, false),
    ("MST7", -7, false),
    ("MST7MDT", -7, true),
    ("PST8", -8, false),
    ("PST8PDT", -8, true),
    ("YST9", -9, false),
    ("YST9YDT", -9, true),
];

/// The zone `Intl` resolves `name` to, if it accepts it.
pub(crate) fn resolve(name: &str) -> Option<Zone> {
    if let Some(seconds) = utc_offset(name) {
        return Some(Zone::Fixed(seconds));
    }
    if let Ok(tz) = name.parse::<engine_tzdata::Tz>() {
        return Some(Zone::Iana(tz));
    }
    if let Some(tz) = TZ_VARIANTS
        .iter()
        .find(|tz| tz.name().eq_ignore_ascii_case(name))
    {
        return Some(Zone::Iana(*tz));
    }
    if let Some((_, target)) = ALIASES
        .iter()
        .find(|(alias, _)| alias.eq_ignore_ascii_case(name))
    {
        return target.parse().ok().map(Zone::Iana);
    }
    let rest = name
        .get(..8)
        .filter(|p| p.eq_ignore_ascii_case("SystemV/"))?;
    let rest = &name[rest.len()..];
    SYSTEM_V
        .iter()
        .find(|(zone, _, _)| zone.eq_ignore_ascii_case(rest))
        .map(|&(_, hours, daylight)| Zone::SystemV {
            standard: hours * 3600,
            daylight,
        })
}

/// A UTC offset as ECMA-402 time zones spell it: a sign (`+`, `-` or U+2212)
/// and `HH`, `HHMM` or `HH:MM`, hours 00 to 23 and minutes 00 to 59.
fn utc_offset(name: &str) -> Option<i32> {
    let mut chars = name.chars();
    let sign = match chars.next()? {
        '+' => 1,
        '-' | '\u{2212}' => -1,
        _ => return None,
    };
    let rest: Vec<char> = chars.collect();
    let digits = |s: &[char]| -> Option<i32> {
        match s {
            [a, b] if a.is_ascii_digit() && b.is_ascii_digit() => {
                Some((*a as i32 - '0' as i32) * 10 + (*b as i32 - '0' as i32))
            }
            _ => None,
        }
    };
    let (hours, minutes) = match rest.len() {
        2 => (digits(&rest)?, 0),
        4 => (digits(&rest[..2])?, digits(&rest[2..])?),
        5 if rest[2] == ':' => (digits(&rest[..2])?, digits(&rest[3..])?),
        _ => return None,
    };
    (hours <= 23 && minutes <= 59).then_some(sign * (hours * 3600 + minutes * 60))
}
