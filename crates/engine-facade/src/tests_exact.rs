//! Schema number validation against an exact reference model. Every value
//! and bound is a rational `n / 10^scale` in `i128`, rendered in many JSON
//! spellings. The model reads an integer parameter as that rational when it
//! is an integer within 64 bits, and a number parameter as the binary64 it
//! equals exactly (checked on the double's integer mantissa and exponent) or
//! of which it is the shortest spelling (std's `{:e}`).

use std::cmp::Ordering;

use proptest::prelude::*;
use proptest::test_runner::Config;
use serde_json::{json, Value};

use crate::exact::Decimal;
use crate::spec::{canonical, Prop, Refusal};

/// `n / 10^scale`.
#[derive(Debug, Clone, Copy)]
struct Q {
    n: i128,
    scale: u32,
}

fn cmp(a: Q, b: Q) -> Ordering {
    let s = a.scale.max(b.scale);
    (a.n * 10i128.pow(s - a.scale)).cmp(&(b.n * 10i128.pow(s - b.scale)))
}

/// Reference parse of a JSON number literal: `mantissa × 10^exp`.
fn reference_parse(text: &str) -> Option<(i128, i64)> {
    let (negative, rest) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text),
    };
    let (number, exp) = match rest.find(['e', 'E']) {
        Some(i) => (&rest[..i], rest[i + 1..].parse::<i64>().ok()?),
        None => (rest, 0),
    };
    let (int, frac) = number.split_once('.').unwrap_or((number, ""));
    let mut mantissa: i128 = 0;
    for c in int.chars().chain(frac.chars()) {
        mantissa = mantissa
            .checked_mul(10)?
            .checked_add(i128::from(c.to_digit(10)?))?;
    }
    Some((
        if negative { -mantissa } else { mantissa },
        exp - frac.len() as i64,
    ))
}

/// Whether `mantissa × 10^exp` equals `q` exactly.
fn equals(q: Q, (mantissa, exp): (i128, i64)) -> bool {
    if mantissa == 0 || q.n == 0 {
        return mantissa == 0 && q.n == 0;
    }
    let shift = exp + i64::from(q.scale);
    let scaled = |x: i128, e: i64| {
        u32::try_from(e)
            .ok()
            .and_then(|e| 10i128.checked_pow(e))
            .and_then(|p| x.checked_mul(p))
    };
    if shift >= 0 {
        scaled(mantissa, shift) == Some(q.n)
    } else {
        scaled(q.n, -shift) == Some(mantissa)
    }
}

/// Whether the finite double `x` equals `q` exactly, from its bits.
fn binary_equals(q: Q, x: f64) -> bool {
    if x == 0.0 || q.n == 0 {
        return x == 0.0 && q.n == 0;
    }
    if (x < 0.0) != (q.n < 0) {
        return false;
    }
    let bits = x.to_bits();
    let raw_exp = ((bits >> 52) & 0x7ff) as i64;
    let fraction = (bits & ((1 << 52) - 1)) as i128;
    let (m, e) = if raw_exp == 0 {
        (fraction, -1074)
    } else {
        (fraction | (1 << 52), raw_exp - 1075)
    };
    // |q.n| / 10^scale == m * 2^e  <=>  |q.n| * 2^-e == m * 10^scale  (e < 0)
    let n = q.n.abs();
    let ten = 10i128.pow(q.scale);
    if e >= 0 {
        u32::try_from(e)
            .ok()
            .and_then(|e| m.checked_mul(1i128.checked_shl(e)?))
            .and_then(|v| v.checked_mul(ten))
            == Some(n)
    } else {
        let shift = u32::try_from(-e).unwrap();
        shift < 127
            && n.checked_mul(1i128 << shift) == m.checked_mul(ten)
            && n.checked_mul(1i128 << shift).is_some()
    }
}

#[derive(Debug, Clone, Copy)]
enum Want {
    Int(Q),
    Float(f64),
    Inexact,
    Schema,
}

/// What the reference reads `text` (with value `q`) as, for a parameter type.
fn reference_read(integer: bool, text: &str, q: Q) -> Want {
    if integer {
        if q.n % 10i128.pow(q.scale) != 0 {
            return Want::Schema;
        }
        let n = q.n / 10i128.pow(q.scale);
        return if n >= i128::from(i64::MIN) && n <= i128::from(u64::MAX) {
            Want::Int(Q { n, scale: 0 })
        } else {
            Want::Inexact
        };
    }
    let x: f64 = text.parse().unwrap();
    let shortest = reference_parse(&format!("{x:e}")).unwrap();
    if x.is_finite() && (binary_equals(q, x) || equals(q, shortest)) {
        Want::Float(x)
    } else {
        Want::Inexact
    }
}

fn order(a: Want, b: Want) -> Ordering {
    match (a, b) {
        (Want::Int(a), Want::Int(b)) => cmp(a, b),
        (Want::Float(a), Want::Float(b)) => a.partial_cmp(&b).unwrap(),
        _ => unreachable!(),
    }
}

#[derive(Debug, Clone)]
struct Spelling {
    style: u8,
    extra_zeros: usize,
    upper: bool,
    plus: bool,
    pad: usize,
    negative_zero: bool,
}

fn render(q: Q, s: &Spelling) -> String {
    let sign = if q.n < 0 || (q.n == 0 && s.negative_zero) {
        "-"
    } else {
        ""
    };
    let magnitude = q.n.unsigned_abs();
    let zeros = "0".repeat(s.extra_zeros);
    if s.style == 0 {
        let unit = 10u128.pow(q.scale);
        let (int, frac) = (magnitude / unit, magnitude % unit);
        if q.scale == 0 && s.extra_zeros == 0 {
            return format!("{sign}{int}");
        }
        let mut digits = if q.scale == 0 {
            String::new()
        } else {
            format!("{frac:0w$}", w = q.scale as usize)
        };
        digits.push_str(&zeros);
        return format!("{sign}{int}.{digits}");
    }
    let digits = magnitude.to_string();
    let mantissa = match (digits.len() > 1, s.extra_zeros > 0) {
        (false, false) => digits.clone(),
        (false, true) => format!("{digits}.{zeros}"),
        (true, _) => format!("{}.{}{zeros}", &digits[..1], &digits[1..]),
    };
    let k = digits.len() as i64 - 1 - i64::from(q.scale);
    let e = if s.upper { 'E' } else { 'e' };
    let k_sign = if k < 0 {
        "-"
    } else if s.plus {
        "+"
    } else {
        ""
    };
    format!(
        "{sign}{mantissa}{e}{k_sign}{}{}",
        "0".repeat(s.pad),
        k.abs()
    )
}

fn q() -> impl Strategy<Value = Q> {
    let centers = prop::sample::select(vec![
        0i128,
        1,
        10,
        1000,
        1 << 53,
        1 << 63,
        9_223_372_036_854_776_000,
        (1 << 64) - 1,
        1 << 64,
        1_000_000_000_000_000_000_000,
    ]);
    let near = (
        centers,
        -3i128..=3,
        any::<bool>(),
        0u32..=3,
        0i128..1000,
        any::<bool>(),
    )
        .prop_map(|(center, k, negative, scale, frac, whole)| {
            let unit = 10i128.pow(scale);
            let frac = if whole { 0 } else { frac % unit };
            let n = (center + k).abs() * unit + frac;
            Q {
                n: if negative { -n } else { n },
                scale,
            }
        });
    let decimals = prop::sample::select(vec![
        Q { n: 1, scale: 1 },
        Q { n: 5, scale: 1 },
        Q { n: 145, scale: 3 },
        Q { n: -25, scale: 1 },
        Q { n: 1, scale: 7 },
        Q {
            n: 30000000000000004,
            scale: 17,
        },
        Q {
            n: 1000000000000000000001,
            scale: 22,
        },
    ]);
    prop_oneof![4 => near, 1 => decimals]
}

fn spelling() -> impl Strategy<Value = Spelling> {
    (
        0u8..2,
        0usize..3,
        any::<bool>(),
        any::<bool>(),
        0usize..2,
        any::<bool>(),
    )
        .prop_map(
            |(style, extra_zeros, upper, plus, pad, negative_zero)| Spelling {
                style,
                extra_zeros,
                upper,
                plus,
                pad,
                negative_zero,
            },
        )
}

fn literal() -> impl Strategy<Value = (Q, String)> {
    (q(), spelling()).prop_map(|(q, s)| (q, render(q, &s)))
}

const KEYS: [&str; 4] = ["minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum"];

fn accepts(bounds: &[Option<Want>; 4], value: Want) -> bool {
    let [min, xmin, max, xmax] = bounds;
    min.is_none_or(|b| order(value, b) != Ordering::Less)
        && xmin.is_none_or(|b| order(value, b) == Ordering::Greater)
        && max.is_none_or(|b| order(value, b) != Ordering::Greater)
        && xmax.is_none_or(|b| order(value, b) == Ordering::Less)
}

/// The value an advertised schema number denotes for a parameter type.
fn advertised(integer: bool, printed: &str) -> Want {
    let (m, e) = reference_parse(printed).unwrap();
    if integer {
        assert!(e >= 0 || m % 10i128.pow((-e) as u32) == 0, "{printed}");
        let n = if e >= 0 {
            m * 10i128.pow(e as u32)
        } else {
            m / 10i128.pow((-e) as u32)
        };
        Want::Int(Q { n, scale: 0 })
    } else {
        Want::Float(printed.parse().unwrap())
    }
}

fn same(a: Want, b: Want) -> bool {
    match (a, b) {
        (Want::Float(a), Want::Float(b)) => a.to_bits() == b.to_bits() || (a == 0.0 && b == 0.0),
        (Want::Int(_), Want::Int(_)) => order(a, b) == Ordering::Equal,
        _ => false,
    }
}

proptest! {
    #![proptest_config(Config { cases: 20_000, failure_persistence: None, ..Config::default() })]

    #[test]
    fn literals_read_exactly_as_the_reference_says(integer in any::<bool>(), case in literal()) {
        let (q, text) = case;
        let kind = if integer { "integer" } else { "number" };
        let want = reference_read(integer, &text, q);
        let prop = Prop::parse(&json!({"type": kind}), "p").unwrap();
        match (want, prop.check(&text)) {
            (Want::Int(n), Ok(input)) => prop_assert!(equals(n, reference_parse(&input).unwrap()) || (input == "-0" && n.n == 0), "{} -> {}", text, input),
            (Want::Float(x), Ok(input)) => prop_assert_eq!(input.parse::<f64>().unwrap().to_bits(), x.to_bits(), "{}", text),
            (Want::Inexact, Err(Refusal::Inexact(_))) | (Want::Schema, Err(Refusal::Schema(_))) => {}
            (want, got) => prop_assert!(false, "{} as {}: want {:?}, got {:?}", text, kind, want, got),
        }
        let canonical = canonical(kind, &text);
        prop_assert_eq!(canonical.is_ok(), matches!(want, Want::Int(_) | Want::Float(_)), "{}", text);
        if let Ok(value) = canonical {
            prop_assert!(same(advertised(integer, &value.to_string()), want), "{} advertised as {}", text, value);
        }
    }

    #[test]
    fn bounds_and_values_compare_exactly(
        integer in any::<bool>(),
        bounds in prop::array::uniform4(prop::option::weighted(0.4, literal())),
        values in prop::collection::vec(literal(), 1..6),
        members in prop::option::weighted(0.25, prop::collection::vec(literal(), 1..4)),
    ) {
        let kind = if integer { "integer" } else { "number" };
        let mut schema = json!({"type": kind});
        let mut kept: [Option<Want>; 4] = [None; 4];
        for (i, bound) in bounds.iter().enumerate() {
            if let Some((q, text)) = bound {
                let want = reference_read(integer, text, *q);
                if let Ok(value) = canonical(kind, text) {
                    schema[KEYS[i]] = value;
                    kept[i] = Some(want);
                }
            }
        }
        let crossed = [kept[0], kept[1]].into_iter().flatten().any(|low| {
            [kept[2], kept[3]].into_iter().flatten().any(|high| order(low, high) == Ordering::Greater)
        });
        let mut choices: Option<Vec<Want>> = None;
        let mut members_ok = true;
        if let Some(members) = &members {
            let read: Vec<(Want, Value)> = members.iter()
                .filter_map(|(q, t)| canonical(kind, t).ok().map(|v| (reference_read(integer, t, *q), v)))
                .collect();
            if !read.is_empty() {
                schema["enum"] = Value::Array(read.iter().map(|(_, v)| v.clone()).collect());
                for (i, (w, _)) in read.iter().enumerate() {
                    members_ok &= accepts(&kept, *w) && read[..i].iter().all(|(p, _)| order(*p, *w) != Ordering::Equal);
                }
                choices = Some(read.iter().map(|(w, _)| *w).collect());
            }
        }
        let parsed = Prop::parse(&schema, "p");
        prop_assert_eq!(parsed.is_ok(), !crossed && members_ok, "{} {:?}", schema, parsed.as_ref().err());
        let Ok(prop) = parsed else { return Ok(()) };
        for (q, text) in values {
            let want = reference_read(integer, &text, q);
            let expected = match want {
                Want::Int(_) | Want::Float(_) => {
                    if accepts(&kept, want) && choices.as_ref().is_none_or(|c| c.iter().any(|m| order(*m, want) == Ordering::Equal)) { "ok" } else { "schema" }
                }
                Want::Inexact => "inexact",
                Want::Schema => "schema",
            };
            let got = match prop.check(&text) {
                Ok(_) => "ok",
                Err(Refusal::Schema(_)) => "schema",
                Err(Refusal::Inexact(_)) => "inexact",
            };
            prop_assert_eq!(got, expected, "{} against {}", text, schema);
        }
    }
}

#[test]
fn named_cases() {
    let int = |schema: Value| Prop::parse(&schema, "p").unwrap();
    let limit = int(json!({"type": "integer", "exclusiveMaximum": 9007199254740993u64}));
    for (text, ok) in [
        ("9007199254740992", true),
        ("9007199254740992.0", true),
        ("9.007199254740992e15", true),
        ("1e3", true),
        ("-9.223372036854775808e18", true),
        ("-0", true),
        ("9007199254740993", false),
        ("9007199254740993.0", false),
    ] {
        assert_eq!(limit.check(text).is_ok(), ok, "{text}");
    }
    let wide = int(json!({"type": "integer"}));
    assert_eq!(
        wide.check("9007199254740993.0"),
        Ok("9007199254740993".into())
    );
    assert_eq!(
        wide.check("-9.223372036854775808e18"),
        Ok("-9223372036854775808".into())
    );
    assert_eq!(
        wide.check("18446744073709551615"),
        Ok("18446744073709551615".into())
    );
    assert_eq!(wide.check("-0"), Ok("-0".into()));
    assert!(matches!(wide.check("1.5"), Err(Refusal::Schema(_))));
    for text in [
        "18446744073709551616",
        "1e+21",
        "-9.223372036854776e18",
        "-9223372036854775809",
        "1e400",
    ] {
        assert!(
            matches!(wide.check(text), Err(Refusal::Inexact(_))),
            "{text}"
        );
    }
    let number = int(json!({"type": "number"}));
    for (text, input) in [
        ("0.5", "0.5"),
        ("0.1", "0.1"),
        ("1e-7", "0.0000001"),
        ("1e+21", "1000000000000000000000"),
        ("-9.223372036854775808e18", "-9223372036854776000"),
        ("-9.223372036854776e18", "-9223372036854776000"),
        (
            "0.1000000000000000055511151231257827021181583404541015625",
            "0.1",
        ),
        ("18446744073709551616", "18446744073709552000"),
        ("9007199254740992.0", "9007199254740992"),
        ("-0", "-0"),
        ("-0.0", "-0"),
    ] {
        assert_eq!(number.check(text), Ok(input.to_string()), "{text}");
    }
    assert_eq!(
        number
            .check("5e-324")
            .map(|s| s.parse::<f64>().unwrap().to_bits()),
        Ok(1)
    );
    for text in [
        "0.1000000000000000000001",
        "1e-400",
        "9007199254740993",
        "2.2250738585072009e-308",
        "1e400",
    ] {
        assert!(
            matches!(number.check(text), Err(Refusal::Inexact(_))),
            "{text}"
        );
    }
    let choices = int(json!({"type": "integer", "enum": [9007199254740993u64]}));
    assert!(choices.check("9007199254740992").is_err());
    assert!(choices.check("9.007199254740993e15").is_ok());
    assert_eq!(
        canonical("integer", "9007199254740993.0"),
        Ok(json!(9007199254740993u64))
    );
    assert_eq!(canonical("number", "100"), Ok(json!(100)));
    assert_eq!(
        canonical("number", "1e+21").map(|v| v.to_string()),
        Ok("1e+21".into())
    );
    assert!(canonical("number", "9007199254740993").is_err());
    assert!(canonical("integer", "0.5").is_err());
    assert!(Decimal::parse("1e99999999999999999999") > Decimal::parse("1.7976931348623157e308"));
    assert!(Decimal::parse("-1e99999999999999999999") < Decimal::parse("-1.7976931348623157e308"));
    assert!(Decimal::parse("1e-99999999999999999999") < Decimal::parse("5e-324"));
    assert!(Decimal::parse("1e-99999999999999999999") > Decimal::parse("0"));
    assert_eq!(
        Decimal::parse("0e99999999999999999999"),
        Decimal::parse("0")
    );
    let class = |r: Result<String, Refusal>| match r {
        Ok(input) => Ok(input),
        Err(Refusal::Schema(_)) => Err("schema"),
        Err(Refusal::Inexact(_)) => Err("inexact"),
    };
    for (text, as_integer, as_number) in [
        ("0e99999999999999999999", Ok("0"), Ok("0")),
        ("-0e-99999999999999999999", Ok("-0"), Ok("-0")),
        ("0.000e+99999999999999999999", Ok("0"), Ok("0")),
        ("1e99999999999999999999", Err("inexact"), Err("inexact")),
        ("1e-99999999999999999999", Err("schema"), Err("inexact")),
        ("-25e-99999999999999999999", Err("schema"), Err("inexact")),
    ] {
        assert_eq!(
            class(wide.check(text)),
            as_integer.map(String::from),
            "integer {text}"
        );
        assert_eq!(
            class(number.check(text)),
            as_number.map(String::from),
            "number {text}"
        );
    }
    assert!(Decimal::parse("-0") == Decimal::parse("0e7"));
}
