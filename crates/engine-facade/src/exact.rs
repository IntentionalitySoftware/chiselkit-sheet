//! Exact reading of JSON number literals, by parameter type.
//!
//! A literal is read from its own text, never through a rounded decode:
//!
//! * an **integer** parameter takes any spelling whose exact decimal value is
//!   an integer within 64 bits (`[-2^63, 2^64-1]`): `9007199254740993.0`,
//!   `1e3` and `-9.223372036854775808e18` are all integers;
//! * a **number** parameter is a binary64. It takes a literal whose exact
//!   decimal value is some binary64 exactly (`0.5`,
//!   `-9.223372036854775808e18`), or that is the shortest round-trip
//!   spelling of the binary64 nearest it (`0.1`, `1e-7`, `1e+21`).
//!
//! Anything else (`0.1000000000000000000001`, `1e-400`, an integer beyond
//! 64 bits) denotes no value the host can keep, and is refused. Integers are
//! compared as `i128`, binary64 values as the exact doubles they denote.

use std::cmp::Ordering;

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
    /// one. An exponent beyond `±2^58` is clamped there: a nonzero value
    /// that large or small is still ordered correctly against every finite
    /// binary64 and 64-bit integer, and zero stays zero.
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
        const CLAMP: i64 = 1 << 58;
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
                exp = (exp * 10 + i64::from(bytes[i] - b'0')).min(CLAMP);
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
            return Some(Decimal {
                negative: false,
                digits,
                exp: 0,
            });
        }
        Some(Decimal {
            negative,
            digits,
            exp,
        })
    }

    /// The exact value of a finite binary64 (at most 767 significant digits).
    pub fn of_f64(x: f64) -> Decimal {
        Decimal::parse(&format!("{x:.800e}")).expect("a finite binary64 prints as a number")
    }

    /// The value as an `i128` when it is an integer that fits.
    pub fn to_i128(&self) -> Option<i128> {
        if self.digits.is_empty() {
            return Some(0);
        }
        if self.exp < 0 {
            return None;
        }
        let mut n: i128 = 0;
        for d in &self.digits {
            n = n.checked_mul(10)?.checked_add(i128::from(*d))?;
        }
        for _ in 0..self.exp {
            n = n.checked_mul(10)?;
        }
        Some(if self.negative { -n } else { n })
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

/// Why a literal was not read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Unread {
    /// Not a JSON number.
    NotNumber,
    /// A number, but not an integer (an integer parameter's schema failure).
    NotInteger,
    /// A number that denotes no value the host can keep: JSON-RPC `-32602`.
    Inexact(String),
}

/// Whether a number literal reads as zero with a leading `-`.
pub fn negative_zero(text: &str) -> bool {
    text.starts_with('-') && Decimal::parse(text).is_some_and(|d| d.digits.is_empty())
}

/// An integer parameter's literal: its exact value within 64 bits.
pub fn integer(text: &str) -> Result<i128, Unread> {
    let value = Decimal::parse(text).ok_or(Unread::NotNumber)?;
    if !(value.digits.is_empty() || value.exp >= 0) {
        return Err(Unread::NotInteger);
    }
    value
        .to_i128()
        .filter(|n| (i128::from(i64::MIN)..=i128::from(u64::MAX)).contains(n))
        .ok_or_else(|| Unread::Inexact(format!("the integer {text} is outside the 64-bit range")))
}

/// A number parameter's literal: the binary64 it denotes exactly, or of
/// which it is the shortest round-trip spelling.
pub fn binary64(text: &str) -> Result<f64, Unread> {
    let value = Decimal::parse(text).ok_or(Unread::NotNumber)?;
    let x: f64 = text.parse().map_err(|_| Unread::NotNumber)?;
    if !x.is_finite() {
        return Err(Unread::Inexact(format!(
            "the number {text} is beyond binary64"
        )));
    }
    let shortest = format!("{x:e}");
    if Decimal::parse(&shortest).as_ref() == Some(&value) || Decimal::of_f64(x) == value {
        Ok(x)
    } else {
        Err(Unread::Inexact(format!(
            "the number {text} is not a binary64; the nearest is {shortest}"
        )))
    }
}
