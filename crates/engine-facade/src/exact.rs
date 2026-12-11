//! Exact comparison of JSON numbers, with no binary floating point.
//!
//! A schema bound or an argument is the decimal number its JSON text
//! denotes. serde_json decodes an integer literal within 64 bits exactly and
//! anything else to the nearest binary64, which prints as the shortest
//! decimal that round-trips. A literal whose own value equals that printed
//! decimal is *exact*: the [`Decimal`] of its decoded `Number` is the
//! literal's value, so validation compares it without rounding. Any other
//! literal (`9007199254740993.0`, `0.1000000000000000000001`,
//! `18446744073709551616`) has no value a host could keep, so it is refused
//! where its text is still visible: by generation in `app.facade.json`, and
//! by both hosts' message router in `tools/call` arguments.

use std::cmp::Ordering;

use serde_json::Number;

/// A finite decimal `± digits × 10^exp`, normalized: no leading or trailing
/// zero digits, and zero is `+[] × 10^0` (so `-0` equals `0`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Decimal {
    negative: bool,
    digits: Vec<u8>,
    exp: i64,
}

impl Decimal {
    /// The value of a JSON number literal, or `None` for text that is not
    /// one or whose exponent does not fit in an `i64`.
    pub fn parse(text: &str) -> Option<Decimal> {
        let bytes = text.as_bytes();
        let mut i = 0;
        let negative = bytes.first() == Some(&b'-');
        if negative {
            i += 1;
        }
        let int_start = i;
        while i < bytes.len() && bytes[i].is_ascii_digit() {
            i += 1;
        }
        let int = &bytes[int_start..i];
        if int.is_empty() || (int.len() > 1 && int[0] == b'0') {
            return None;
        }
        let mut frac: &[u8] = &[];
        if bytes.get(i) == Some(&b'.') {
            let start = i + 1;
            i = start;
            while i < bytes.len() && bytes[i].is_ascii_digit() {
                i += 1;
            }
            frac = &bytes[start..i];
            if frac.is_empty() {
                return None;
            }
        }
        let mut exp: i64 = 0;
        if matches!(bytes.get(i), Some(b'e' | b'E')) {
            i += 1;
            let minus = match bytes.get(i) {
                Some(b'-') => {
                    i += 1;
                    true
                }
                Some(b'+') => {
                    i += 1;
                    false
                }
                _ => false,
            };
            let start = i;
            while i < bytes.len() && bytes[i].is_ascii_digit() {
                exp = exp
                    .checked_mul(10)?
                    .checked_add(i64::from(bytes[i] - b'0'))?;
                i += 1;
            }
            if i == start {
                return None;
            }
            if minus {
                exp = -exp;
            }
        }
        if i != bytes.len() {
            return None;
        }
        let mut digits: Vec<u8> = int.iter().chain(frac).map(|d| d - b'0').collect();
        let mut exp = exp.checked_sub(i64::try_from(frac.len()).ok()?)?;
        let lead = digits.iter().take_while(|&&d| d == 0).count();
        digits.drain(..lead);
        while digits.last() == Some(&0) {
            digits.pop();
            exp = exp.checked_add(1)?;
        }
        if digits.is_empty() {
            return Some(Decimal::zero());
        }
        Some(Decimal {
            negative,
            digits,
            exp,
        })
    }

    fn zero() -> Decimal {
        Decimal {
            negative: false,
            digits: Vec::new(),
            exp: 0,
        }
    }

    /// The exact value of a decoded number: its integer, or the shortest
    /// decimal that round-trips its binary64.
    pub fn of(number: &Number) -> Decimal {
        Decimal::parse(&number.to_string()).expect("serde_json prints a JSON number")
    }

    pub fn is_integer(&self) -> bool {
        self.digits.is_empty() || self.exp >= 0
    }

    fn cmp_magnitude(&self, other: &Decimal) -> Ordering {
        match (self.digits.is_empty(), other.digits.is_empty()) {
            (true, true) => return Ordering::Equal,
            (true, false) => return Ordering::Less,
            (false, true) => return Ordering::Greater,
            _ => {}
        }
        let order = |d: &Decimal| i128::from(d.exp) + d.digits.len() as i128;
        order(self)
            .cmp(&order(other))
            .then_with(|| self.digits.cmp(&other.digits))
    }
}

impl Ord for Decimal {
    fn cmp(&self, other: &Decimal) -> Ordering {
        match (self.negative, other.negative) {
            (false, true) => Ordering::Greater,
            (true, false) => Ordering::Less,
            (false, false) => self.cmp_magnitude(other),
            (true, true) => other.cmp_magnitude(self),
        }
    }
}

impl PartialOrd for Decimal {
    fn partial_cmp(&self, other: &Decimal) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

/// Whether a JSON number literal decodes to exactly the value it denotes.
pub fn exact(literal: &str) -> bool {
    match (
        Decimal::parse(literal),
        serde_json::from_str::<Number>(literal),
    ) {
        (Some(value), Ok(number)) => value == Decimal::of(&number),
        _ => false,
    }
}

/// The first number literal in valid JSON text that is not [`exact`].
pub fn first_inexact(json: &str) -> Option<&str> {
    let bytes = json.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'"' => {
                i += 1;
                while i < bytes.len() && bytes[i] != b'"' {
                    i += if bytes[i] == b'\\' { 2 } else { 1 };
                }
                i += 1;
            }
            b'-' | b'0'..=b'9' => {
                let start = i;
                while i < bytes.len()
                    && matches!(bytes[i], b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9')
                {
                    i += 1;
                }
                let literal = &json[start..i];
                if !exact(literal) {
                    return Some(literal);
                }
            }
            _ => i += 1,
        }
    }
    None
}
