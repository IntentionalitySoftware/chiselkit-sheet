//! A1 references: parsing facade refs and scanning formula text.

use regex_lite::Regex;
use std::sync::OnceLock;

/// A rectangular block of cells on one sheet, addressed by stable sheet ID.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Range {
    pub sheet_id: u32,
    pub sheet: String,
    pub top: i32,
    pub left: i32,
    pub bottom: i32,
    pub right: i32,
}

pub type Cell = (u32, i32, i32);

impl Range {
    pub fn len(&self) -> usize {
        ((self.bottom - self.top + 1) * (self.right - self.left + 1)) as usize
    }

    pub fn shape(&self) -> (usize, usize) {
        (
            (self.bottom - self.top + 1) as usize,
            (self.right - self.left + 1) as usize,
        )
    }

    /// Row-major cells.
    pub fn cells(&self) -> Vec<Cell> {
        let mut out = Vec::with_capacity(self.len());
        for r in self.top..=self.bottom {
            for c in self.left..=self.right {
                out.push((self.sheet_id, r, c));
            }
        }
        out
    }
}

fn ref_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?:(?:'(?P<qs>(?:[^']|'')+)'|(?P<s>[A-Za-z_][A-Za-z0-9_.]*))!)?\$?(?P<c1>[A-Za-z]{1,3})\$?(?P<r1>[0-9]+)(?::\$?(?P<c2>[A-Za-z]{1,3})\$?(?P<r2>[0-9]+))?",
        )
        .unwrap()
    })
}

pub fn column_number(letters: &str) -> Option<i32> {
    let mut n: i32 = 0;
    for ch in letters.chars() {
        let d = ch.to_ascii_uppercase() as i32 - 'A' as i32 + 1;
        if !(1..=26).contains(&d) {
            return None;
        }
        n = n * 26 + d;
    }
    (1..=16_384).contains(&n).then_some(n)
}

pub fn column_letters(mut n: i32) -> String {
    let mut s = Vec::new();
    while n > 0 {
        let r = (n - 1) % 26;
        s.push((b'A' + r as u8) as char);
        n = (n - 1) / 26;
    }
    s.iter().rev().collect()
}

pub fn quote_sheet(name: &str) -> String {
    if name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
        && !name.starts_with(|c: char| c.is_ascii_digit())
    {
        name.to_string()
    } else {
        format!("'{}'", name.replace('\'', "''"))
    }
}

pub fn a1(sheet: &str, row: i32, col: i32) -> String {
    format!("{}!{}{}", quote_sheet(sheet), column_letters(col), row)
}

struct Hit {
    sheet: Option<String>,
    top: i32,
    left: i32,
    bottom: i32,
    right: i32,
}

fn hits(text: &str) -> Vec<Hit> {
    let bytes = text.as_bytes();
    let mut out = Vec::new();
    for caps in ref_regex().captures_iter(text) {
        let m = caps.get(0).unwrap();
        let before = if m.start() == 0 {
            None
        } else {
            Some(bytes[m.start() - 1])
        };
        let after = bytes.get(m.end()).copied();
        if before.is_some_and(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'.' || b == b'$')
        {
            continue;
        }
        if after.is_some_and(|b| {
            b.is_ascii_alphanumeric() || b == b'_' || b == b'(' || b == b'.' || b == b'!'
        }) {
            continue;
        }
        let sheet = caps
            .name("qs")
            .map(|s| s.as_str().replace("''", "'"))
            .or_else(|| caps.name("s").map(|s| s.as_str().to_string()));
        let (Some(c1), Ok(r1)) = (column_number(&caps["c1"]), caps["r1"].parse::<i32>()) else {
            continue;
        };
        let (c2, r2) = match (caps.name("c2"), caps.name("r2")) {
            (Some(c), Some(r)) => match (column_number(c.as_str()), r.as_str().parse::<i32>()) {
                (Some(c), Ok(r)) => (c, r),
                _ => continue,
            },
            _ => (c1, r1),
        };
        if r1 < 1 || r2 < 1 {
            continue;
        }
        out.push(Hit {
            sheet,
            top: r1.min(r2),
            left: c1.min(c2),
            bottom: r1.max(r2),
            right: c1.max(c2),
        });
    }
    out
}

/// Parses a facade ref such as `Assumptions!C5:G5` or `'My Sheet'!B2`.
pub fn parse_ref(text: &str, catalog: &[(u32, String)]) -> Result<Range, String> {
    let all = hits(text.trim());
    let [hit] = all.as_slice() else {
        return Err(format!("'{text}' is not a single A1 cell or range"));
    };
    let Some(name) = &hit.sheet else {
        return Err(format!("'{text}' must name its sheet, e.g. Sheet1!A1"));
    };
    let (id, sheet) = catalog
        .iter()
        .find(|(_, n)| n.eq_ignore_ascii_case(name))
        .ok_or_else(|| format!("'{text}': no sheet named '{name}'"))?;
    Ok(Range {
        sheet_id: *id,
        sheet: sheet.clone(),
        top: hit.top,
        left: hit.left,
        bottom: hit.bottom,
        right: hit.right,
    })
}

/// Cell references in formula text, resolved against the formula's own sheet.
/// Spike stand-in for M3: it does not see defined names, INDIRECT or OFFSET.
pub fn precedents(formula: &str, home: u32, catalog: &[(u32, String)], cap: usize) -> Vec<Cell> {
    let mut scrubbed = String::with_capacity(formula.len());
    let mut in_string = false;
    for ch in formula.chars() {
        if ch == '"' {
            in_string = !in_string;
            scrubbed.push(' ');
        } else if in_string {
            scrubbed.push(' ');
        } else {
            scrubbed.push(ch);
        }
    }
    let mut out = Vec::new();
    for hit in hits(&scrubbed) {
        let sheet_id = match &hit.sheet {
            None => home,
            Some(name) => match catalog.iter().find(|(_, n)| n.eq_ignore_ascii_case(name)) {
                Some((id, _)) => *id,
                None => continue,
            },
        };
        for r in hit.top..=hit.bottom {
            for c in hit.left..=hit.right {
                if out.len() >= cap {
                    return out;
                }
                out.push((sheet_id, r, c));
            }
        }
    }
    out
}
