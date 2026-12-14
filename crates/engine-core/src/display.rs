//! M11 display (docs/contracts/m11.md §3): the string Excel shows for a cell,
//! en-US, width-independent. IronCalc's formatter renders every number
//! format it gets right; this module adds Excel's General, half-away-from-zero
//! rounding, text sections, fractions, `A/P` and three-digit exponents
//! (tests/m11/deviations.toml). `TEXT()` keeps IronCalc's formatter.

use engine_base::formatter::format::format_number;
use engine_base::locale::get_default_locale;
use engine_base::types::DateSystem;

/// The display of a number under the format code `format`.
pub fn number(x: f64, format: &str, system: DateSystem) -> String {
    if format.eq_ignore_ascii_case("general") {
        return general(x);
    }
    let sections = split(format);
    let section = pick(x, &sections);
    if let Some(section) = section {
        if is_fraction(section) {
            return fraction(x, section, sections.len() > 1 && x < 0.0);
        }
    }
    let short = has_short_ampm(format);
    let code = if short {
        replace_short_ampm(format)
    } else {
        format.to_string()
    };
    let mut value = x;
    let mut shift = 0;
    if let Some(section) = section.filter(|s| !is_date(s)) {
        if is_exponent(section) {
            let e = if value == 0.0 {
                0
            } else {
                value.abs().log10().floor() as i32
            };
            if e.abs() >= 99 {
                shift = (e / 3) * 3;
                value /= 10f64.powi(shift);
            }
        } else if let Some(power) = tie(value, section) {
            value = value.signum() * scale(scale(value.abs(), power).floor() + 1.0, -power);
        }
    }
    let mut text = format_number(value, &code, get_default_locale(), system).text;
    if shift != 0 {
        text = add_exponent(&text, shift);
    }
    if short {
        for (long, one) in [
            ("\u{1}AM", "A"),
            ("\u{1}PM", "P"),
            ("\u{1}am", "a"),
            ("\u{1}pm", "p"),
        ] {
            text = text.replace(long, one);
        }
    }
    text
}

/// The display of a text cell: through the format's text section, if any.
pub fn text(value: &str, format: &str) -> String {
    let sections = split(format);
    let section = match sections.len() {
        4 => Some(sections[3]),
        _ => sections.iter().copied().find(|s| bare(s).contains('@')),
    };
    let Some(section) = section else {
        return value.to_string();
    };
    let mut out = String::new();
    let mut chars = section.chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => out.extend(chars.by_ref().take_while(|&c| c != '"')),
            '\\' => out.extend(chars.next()),
            '_' => {
                chars.next();
                out.push(' ');
            }
            '*' => {
                chars.next();
            }
            '[' => {
                chars.by_ref().find(|&c| c == ']');
            }
            '@' => out.push_str(value),
            c => out.push(c),
        }
    }
    out
}

/// Excel's General in a column wide enough: at most 11 characters, not
/// counting a leading minus.
pub fn general(x: f64) -> String {
    if x == 0.0 || !x.is_finite() {
        return "0".into();
    }
    let sign = if x < 0.0 { "-" } else { "" };
    let a = x.abs();
    if (1e-4..1e11).contains(&a) {
        for places in (0..=10).rev() {
            let body = trim_zeros(&round_fixed(a, places));
            if body.len() <= 11 {
                return format!("{sign}{body}");
            }
        }
    }
    let mut body = String::new();
    for decimals in (0..=5).rev() {
        body = scientific(a, decimals);
        if body.len() <= 11 {
            break;
        }
    }
    format!("{sign}{body}")
}

/// `a` (positive) as `d.ddddE+xx` with at most `decimals` decimals, rounded
/// half away from zero, without trailing decimal zeros.
fn scientific(a: f64, decimals: usize) -> String {
    let mut e = a.log10().floor() as i32;
    let digits = |e: i32| round_fixed(a / 10f64.powi(e), decimals);
    let mut mantissa = digits(e);
    if mantissa.starts_with("10") {
        e += 1;
        mantissa = digits(e);
    } else if mantissa.starts_with('0') {
        e -= 1;
        mantissa = digits(e);
    }
    let sign = if e < 0 { '-' } else { '+' };
    format!("{}E{sign}{:02}", trim_zeros(&mantissa), e.abs())
}

/// `a` (non-negative) with `places` decimals, rounded half away from zero on
/// its decimal expansion.
fn round_fixed(a: f64, places: usize) -> String {
    let long = format!("{:.*}", places + 30, a);
    let (int, frac) = long.split_once('.').unwrap_or((&long, ""));
    let mut digits: Vec<u8> = int.bytes().chain(frac.bytes().take(places)).collect();
    if frac.as_bytes().get(places).is_some_and(|&d| d >= b'5') {
        let mut i = digits.len();
        loop {
            if i == 0 {
                digits.insert(0, b'1');
                break;
            }
            i -= 1;
            if digits[i] == b'9' {
                digits[i] = b'0';
            } else {
                digits[i] += 1;
                break;
            }
        }
    }
    let split = digits.len() - places;
    let mut out = String::from_utf8_lossy(&digits[..split]).into_owned();
    if places > 0 {
        out.push('.');
        out.push_str(&String::from_utf8_lossy(&digits[split..]));
    }
    out
}

fn trim_zeros(text: &str) -> String {
    if !text.contains('.') {
        return text.to_string();
    }
    text.trim_end_matches('0').trim_end_matches('.').to_string()
}

/// The sections of a format code, split at unquoted semicolons.
fn split(format: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let (mut start, mut quoted, mut escaped) = (0, false, false);
    for (i, c) in format.char_indices() {
        if escaped {
            escaped = false;
            continue;
        }
        match c {
            '\\' if !quoted => escaped = true,
            '"' => quoted = !quoted,
            ';' if !quoted => {
                out.push(&format[start..i]);
                start = i + 1;
            }
            _ => {}
        }
    }
    out.push(&format[start..]);
    out
}

/// The section a number uses (sign sections; conditions are left to IronCalc).
fn pick<'a>(x: f64, sections: &[&'a str]) -> Option<&'a str> {
    if sections
        .iter()
        .any(|s| s.contains("[<") || s.contains("[>") || s.contains("[="))
    {
        return None;
    }
    Some(match sections.len() {
        1 => sections[0],
        2 if x < 0.0 => sections[1],
        2 => sections[0],
        _ if x < 0.0 => sections[1],
        _ if x == 0.0 => sections[2],
        _ => sections[0],
    })
}

/// The section with quoted text, escapes, fills, padding and colors removed
/// (elapsed-time brackets `[h]` are kept as `h`).
fn bare(section: &str) -> String {
    let mut out = String::new();
    let mut chars = section.chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => {
                chars.by_ref().find(|&c| c == '"');
            }
            '\\' | '_' | '*' => {
                chars.next();
            }
            '[' => {
                let inner: String = chars.by_ref().take_while(|&c| c != ']').collect();
                let lower = inner.to_ascii_lowercase();
                if matches!(lower.as_str(), "h" | "hh" | "m" | "mm" | "s" | "ss") {
                    out.push_str(&lower);
                }
            }
            c => out.push(c),
        }
    }
    out
}

fn is_date(section: &str) -> bool {
    let b = bare(section).to_ascii_lowercase();
    b.contains(['y', 'd', 'h', 's', 'm']) || b.contains("a/p")
}

fn is_exponent(section: &str) -> bool {
    let b = bare(section);
    ["E+", "E-", "e+", "e-"].iter().any(|e| b.contains(e))
}

fn is_fraction(section: &str) -> bool {
    !is_date(section) && bare(section).contains('/')
}

/// When `x` sits exactly halfway between two displays of this fixed-point
/// section (IronCalc rounds to even, Excel away from zero), the power of ten
/// that scales it to the tie `n.5`.
fn tie(x: f64, section: &str) -> Option<i32> {
    let b = bare(section);
    let placeholder = |c: char| matches!(c, '0' | '#' | '?');
    let (int, frac) = b.split_once('.').unwrap_or((&b, ""));
    if !int.chars().chain(frac.chars()).any(placeholder) {
        return None;
    }
    let places = frac.chars().filter(|&c| placeholder(c)).count() as i32;
    let percent = b.matches('%').count() as i32;
    let last = b.rfind(placeholder).unwrap_or(0);
    let scaling = b[last..].chars().skip(1).take_while(|&c| c == ',').count() as i32;
    let power = places + 2 * percent - 3 * scaling;
    let scaled = scale(x.abs(), power);
    (scaled.is_finite() && scaled < 1e15 && scaled.fract() == 0.5).then_some(power)
}

/// `x` times 10^`power`, exact where the result is.
fn scale(x: f64, power: i32) -> f64 {
    if power >= 0 {
        x * 10f64.powi(power)
    } else {
        x / 10f64.powi(-power)
    }
}

fn has_short_ampm(format: &str) -> bool {
    bare(format).to_ascii_lowercase().contains("a/p")
}

/// `A/P` as `AM/PM`, marked so the result can be shortened afterwards.
fn replace_short_ampm(format: &str) -> String {
    let mut out = String::new();
    let mut rest = format;
    let mut quoted = false;
    while let Some(c) = rest.chars().next() {
        if c == '"' {
            quoted = !quoted;
        }
        if !quoted
            && rest.len() >= 3
            && rest.is_char_boundary(3)
            && rest[..3].eq_ignore_ascii_case("a/p")
        {
            out.push_str(if rest.starts_with('a') {
                "\"\u{1}\"am/pm"
            } else {
                "\"\u{1}\"AM/PM"
            });
            rest = &rest[3..];
            continue;
        }
        out.push(c);
        rest = &rest[c.len_utf8()..];
    }
    out
}

/// IronCalc's exponent for a scaled mantissa, increased by `shift`.
fn add_exponent(text: &str, shift: i32) -> String {
    let Some(pos) = text.rfind(['E', 'e']) else {
        return text.to_string();
    };
    let (head, tail) = text.split_at(pos + 1);
    let digits: String = tail.chars().filter(char::is_ascii_digit).collect();
    let Ok(e) = digits.parse::<i32>() else {
        return text.to_string();
    };
    let e = if tail.starts_with('-') { -e } else { e } + shift;
    let sign = if e < 0 { "-" } else { "+" };
    format!("{head}{sign}{:0width$}", e.abs(), width = digits.len())
}

/// A fraction section (`# ?/?`, `# ???/???`, `# ?/4`), as Excel shows it.
fn fraction(x: f64, section: &str, signed_section: bool) -> String {
    let b = bare(section);
    let Some(slash) = b.find('/') else {
        return general(x);
    };
    let (left, right) = (b[..slash].trim_end(), &b[slash + 1..]);
    let placeholder = |c: char| matches!(c, '0' | '#' | '?');
    let num_start = left
        .rfind(|c: char| !placeholder(c))
        .map(|i| i + 1)
        .unwrap_or(0);
    let numerator = &left[num_start..];
    let whole = &left[..num_start];
    let has_whole = whole.chars().any(placeholder);
    let den_text: String = right
        .chars()
        .take_while(|&c| placeholder(c) || c.is_ascii_digit())
        .collect();
    let fixed = den_text.parse::<u64>().ok().filter(|&d| d > 0);
    let a = x.abs();
    let (mut int, frac) = if has_whole {
        (a.trunc(), a.fract())
    } else {
        (0.0, a)
    };
    let (mut num, den) = match fixed {
        Some(d) => ((frac * d as f64).round() as u64, d),
        None => best_fraction(
            frac.fract(),
            10u64.pow(den_text.len().clamp(1, 4) as u32) - 1,
        ),
    };
    if !has_whole {
        num += frac.trunc() as u64 * den;
    } else if num == den {
        int += 1.0;
        num = 0;
    }
    let mut out = String::new();
    if x < 0.0 && !signed_section && (int > 0.0 || num > 0) {
        out.push('-');
    }
    let width = numerator.len();
    let den_width = den_text.len();
    if has_whole {
        if int > 0.0 || num == 0 || whole.contains('0') {
            out.push_str(&format!("{int}"));
        }
        out.push(' ');
        if num == 0 {
            out.push_str(&" ".repeat(width + 1 + den_width));
            return out;
        }
    }
    out.push_str(&format!("{num:>width$}/"));
    match fixed {
        Some(_) => out.push_str(&den_text),
        None => out.push_str(&format!("{den:<den_width$}")),
    }
    out
}

/// The fraction n/d nearest to `frac` (in [0, 1)) with d at most `max`.
fn best_fraction(frac: f64, max: u64) -> (u64, u64) {
    let mut best = (frac.round() as u64, 1u64);
    let mut error = (frac - frac.round()).abs();
    for d in 2..=max {
        if error == 0.0 {
            break;
        }
        let n = (frac * d as f64).round();
        let e = (frac - n / d as f64).abs();
        if e < error {
            best = (n as u64, d);
            error = e;
        }
    }
    best
}

#[cfg(test)]
mod tests {
    use super::*;

    const S: DateSystem = DateSystem::Excel1900;

    #[test]
    fn excel_table() {
        for (x, code, want) in [
            (5.25, "# ???/???", "5   1/4  "),
            (5.3, "# ???/???", "5   3/10 "),
            (1.25, "# ?/4", "1 1/4"),
            (2.5, "0", "3"),
            (0.125, "0.00", "0.13"),
            (-1.5, "0", "-2"),
            (0.125, "0%", "13%"),
            (12250000.0, "0.0,,", "12.3"),
            (0.5, "#,##0", "1"),
            (1.5e300, "0.00E+00", "1.50E+300"),
            (1234.5, "0.00E+00", "1.23E+03"),
            (0.25, "h:mm:ss A/P", "6:00:00 A"),
        ] {
            assert_eq!(number(x, code, S), want, "{x} as {code}");
        }
        assert_eq!(
            text("abc", "[Blue]#,##0.00_);[Red](#,##0.00);0.00;\"sales \"@"),
            "sales abc"
        );
        assert_eq!(
            text("abc", "\"gross receipts for \"@"),
            "gross receipts for abc"
        );
        assert_eq!(text("abc", "0.00"), "abc");
    }

    #[test]
    fn general_rule() {
        for (x, want) in [
            (0.1 + 0.2, "0.3"),
            (1.0 / 3.0, "0.333333333"),
            (-1.0 / 3.0, "-0.333333333"),
            (2.0 / 3.0, "0.666666667"),
            (1234.56789012, "1234.56789"),
            (12345678901.0, "12345678901"),
            (123456789012.0, "1.23457E+11"),
            (std::f64::consts::PI * 1e9, "3141592654"),
            (1234567890.12, "1234567890"),
            (0.0001234, "0.0001234"),
            (100000.0, "100000"),
            (2f64.sqrt(), "1.414213562"),
            (1e-20, "1E-20"),
            (1.5e300, "1.5E+300"),
        ] {
            assert_eq!(general(x), want, "{x}");
        }
    }
}
