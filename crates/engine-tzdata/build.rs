use std::fmt::Write as _;
use std::io::{BufRead, BufReader};
use std::{env, fs, fs::File, path::Path};

use parse_zoneinfo::line::{DaySpec, Line, TimeType, Year};
use parse_zoneinfo::table::{Saving, Table, TableBuilder};
use parse_zoneinfo::FILES;

/// chrono-tz-build expands recurring rules for the years 1800 to 2099 only.
const LAST_EXPANDED: i64 = 2099;

fn main() {
    println!("cargo:rerun-if-changed=tz");
    let out = env::var("OUT_DIR").unwrap();
    chrono_tz_build::main(Path::new(&out), false, false);

    let mut builder = TableBuilder::new();
    for name in FILES {
        let file = File::open(Path::new("tz").join(name)).unwrap();
        for line in BufReader::new(file).lines() {
            let mut line = line.unwrap();
            if let Some(i) = line.find('#') {
                line.truncate(i);
            }
            builder.add_line(Line::new(&line).unwrap()).unwrap();
        }
    }
    let table = builder.build();
    let mut zones: Vec<(&str, String)> = Vec::new();
    for zone in table.zonesets.keys() {
        if let Some(rules) = final_rules(&table, zone) {
            zones.push((zone, rules.clone()));
            for (link, target) in &table.links {
                if target == zone {
                    zones.push((link, rules.clone()));
                }
            }
        }
    }
    zones.sort();
    let mut code = String::from("pub(crate) const FINAL_RULES: &[(&str, Zone)] = &[\n");
    for (name, rules) in zones {
        writeln!(code, "    ({name:?}, {rules}),").unwrap();
    }
    code.push_str("];\n");
    fs::write(Path::new(&out).join("final_rules.rs"), code).unwrap();
}

/// The zone's final rules, ICU's `finalRule` (the POSIX TZ footer): the
/// rules that run to `max` on the zone's last line, as a `Zone` literal.
/// They must be the only rules in effect from the year before the last
/// expanded one, so that they continue the generated table exactly.
fn final_rules(table: &Table, zone: &str) -> Option<String> {
    let lines = &table.zonesets[zone];
    let last = lines.last().unwrap();
    assert!(last.end_time.is_none(), "{zone}");
    let Saving::Multiple(name) = &last.saving else {
        return None;
    };
    let rules = &table.rulesets[name];
    let mut finals: Vec<_> = rules
        .iter()
        .filter(|r| r.to_year == Some(Year::Maximum))
        .collect();
    if finals.is_empty() {
        return None;
    }
    let start = lines.iter().rev().nth(1).and_then(|z| z.end_time.as_ref());
    assert!(
        start.is_none_or(|t| t.year() < LAST_EXPANDED - 1),
        "{zone}: last line starts late"
    );
    for rule in rules {
        let late = (LAST_EXPANDED - 1..=LAST_EXPANDED).any(|y| rule.applies_to_year(y));
        assert_eq!(late, rule.to_year == Some(Year::Maximum), "{zone}: {name}");
    }
    finals.sort_by_key(|r| r.month as u32);
    let mut months: Vec<u32> = finals.iter().map(|r| r.month as u32).collect();
    months.dedup();
    assert_eq!(
        months.len(),
        finals.len(),
        "{zone}: two final rules in one month"
    );
    let mut out = format!("Zone {{ standard: {}, rules: &[", last.offset);
    for rule in finals {
        let day = match rule.day {
            DaySpec::Ordinal(d) => format!("Day::Ordinal({d})"),
            DaySpec::Last(w) => format!("Day::Last({})", w as u32),
            DaySpec::LastOnOrBefore(w, d) => format!("Day::LastOnOrBefore({}, {d})", w as u32),
            DaySpec::FirstOnOrAfter(w, d) => format!("Day::FirstOnOrAfter({}, {d})", w as u32),
        };
        let time_type = match rule.time_type {
            TimeType::Wall => "Wall",
            TimeType::Standard => "Standard",
            TimeType::UTC => "Utc",
        };
        write!(
            out,
            "Rule {{ month: {}, day: {day}, time: {}, time_type: TimeType::{time_type}, save: {} }}, ",
            rule.month as u32, rule.time, rule.time_to_add
        )
        .unwrap();
    }
    out.push_str("] }");
    Some(out)
}
