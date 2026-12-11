//! Schema number validation against an exact reference model: every value
//! and bound is a rational `n / 10^scale` in `i128`, rendered in many JSON
//! spellings, and nothing in the model touches binary floating point except
//! deciding which literals serde_json can keep exactly.

use std::cmp::Ordering;

use proptest::prelude::*;
use proptest::test_runner::Config;
use serde_json::{json, Value};

use crate::exact::{exact, first_inexact, Decimal};
use crate::spec::Prop;

/// `n / 10^scale`.
#[derive(Debug, Clone, Copy)]
struct Q {
    n: i128,
    scale: u32,
}

fn pow10(e: u32) -> Option<i128> {
    10i128.checked_pow(e)
}

fn cmp(a: Q, b: Q) -> Ordering {
    let s = a.scale.max(b.scale);
    (a.n * pow10(s - a.scale).unwrap()).cmp(&(b.n * pow10(s - b.scale).unwrap()))
}

/// Reference parse of a JSON number literal: `mantissa × 10^exp`, or
/// `None` beyond `i128`.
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
    let mantissa = if negative { -mantissa } else { mantissa };
    Some((mantissa, exp - frac.len() as i64))
}

/// Whether `mantissa × 10^exp` equals `q` exactly.
fn equals(q: Q, (mantissa, exp): (i128, i64)) -> bool {
    if mantissa == 0 || q.n == 0 {
        return mantissa == 0 && q.n == 0;
    }
    let shift = exp + i64::from(q.scale);
    if shift >= 0 {
        u32::try_from(shift)
            .ok()
            .and_then(pow10)
            .and_then(|p| mantissa.checked_mul(p))
            .is_some_and(|m| m == q.n)
    } else {
        u32::try_from(-shift)
            .ok()
            .and_then(pow10)
            .and_then(|p| q.n.checked_mul(p))
            .is_some_and(|n| n == mantissa)
    }
}

/// Whether serde_json keeps the value `q` of `text` exactly: an integer
/// literal within 64 bits, or a literal equal to the shortest decimal of its
/// nearest binary64 (std's correctly rounded parse and shortest `{:e}`).
fn reference_exact(text: &str, q: Q) -> bool {
    let integer = !text.contains(['.', 'e', 'E']);
    if integer
        && q.n >= i128::from(i64::MIN)
        && q.n <= i128::from(u64::MAX)
        && !text.starts_with("-0")
    {
        return true;
    }
    let x: f64 = text.parse().unwrap();
    x.is_finite() && reference_parse(&format!("{x:e}")).is_some_and(|shortest| equals(q, shortest))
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
    let centers =
        prop::sample::select(vec![0i128, 1, 10, 1 << 53, 1 << 63, (1 << 64) - 1, 1 << 64]);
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
        Q { n: 145, scale: 3 },
        Q { n: -25, scale: 1 },
        Q { n: 1, scale: 0 },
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

fn reference_accepts(integer: bool, bounds: &[Option<Q>; 4], value: Q) -> bool {
    let [min, xmin, max, xmax] = bounds;
    !(integer && value.n % 10i128.pow(value.scale) != 0)
        && min.is_none_or(|b| cmp(value, b) != Ordering::Less)
        && xmin.is_none_or(|b| cmp(value, b) == Ordering::Greater)
        && max.is_none_or(|b| cmp(value, b) != Ordering::Greater)
        && xmax.is_none_or(|b| cmp(value, b) == Ordering::Less)
}

proptest! {
    #![proptest_config(Config { cases: 20_000, failure_persistence: None, ..Config::default() })]

    #[test]
    fn literals_are_exact_exactly_when_the_reference_says(case in literal()) {
        let (q, text) = case;
        prop_assert_eq!(exact(&text), reference_exact(&text, q), "{}", text);
        prop_assert_eq!(first_inexact(&format!("{{\"a\":[\"9.0e\",{text}]}}")).is_some(), !reference_exact(&text, q));
        if exact(&text) {
            let printed = serde_json::from_str::<Value>(&text).unwrap().to_string();
            prop_assert!(equals(q, reference_parse(&printed).unwrap()), "{} printed as {}", text, printed);
        }
    }

    #[test]
    fn bounds_and_values_compare_exactly(
        integer in any::<bool>(),
        bounds in prop::array::uniform4(prop::option::weighted(0.4, literal())),
        values in prop::collection::vec(literal(), 1..6),
        members in prop::option::weighted(0.25, prop::collection::vec(literal(), 1..4)),
    ) {
        let mut schema = json!({"type": if integer { "integer" } else { "number" }});
        let mut kept: [Option<Q>; 4] = [None; 4];
        for (i, bound) in bounds.iter().enumerate() {
            if let Some((q, text)) = bound {
                if !reference_exact(text, *q) {
                    continue;
                }
                let value: Value = serde_json::from_str(text).unwrap();
                schema[KEYS[i]] = value;
                kept[i] = Some(*q);
            }
        }
        let low = [kept[0], kept[1]].into_iter().flatten().max_by(|a, b| cmp(*a, *b));
        let high = [kept[2], kept[3]].into_iter().flatten().min_by(|a, b| cmp(*a, *b));
        let consistent = !matches!((low, high), (Some(l), Some(h)) if cmp(l, h) == Ordering::Greater);
        let mut choices: Option<Vec<Q>> = None;
        let mut members_ok = true;
        if let Some(members) = &members {
            let members: Vec<_> = members.iter().filter(|(q, t)| reference_exact(t, *q)).collect();
            if !members.is_empty() {
                schema["enum"] = Value::Array(members.iter().map(|(_, t)| serde_json::from_str(t).unwrap()).collect());
                for (i, (q, _)) in members.iter().enumerate() {
                    members_ok &= reference_accepts(integer, &kept, *q)
                        && members[..i].iter().all(|(p, _)| cmp(*p, *q) != Ordering::Equal);
                }
                choices = Some(members.iter().map(|(q, _)| *q).collect());
            }
        }
        let parsed = Prop::parse(&schema, "p");
        prop_assert_eq!(parsed.is_ok(), consistent && members_ok, "{} {:?}", schema, parsed.as_ref().err());
        let Ok(prop) = parsed else { return Ok(()) };
        let advertised = schema.to_string();
        for (i, key) in KEYS.iter().enumerate() {
            if let Some(q) = kept[i] {
                let printed = serde_json::from_str::<Value>(&advertised).unwrap()[key].to_string();
                prop_assert!(equals(q, reference_parse(&printed).unwrap()), "{} advertised as {}", key, printed);
            }
        }
        for (q, text) in values {
            let want = reference_exact(&text, q)
                && reference_accepts(integer, &kept, q)
                && choices.as_ref().is_none_or(|c| c.iter().any(|m| cmp(*m, q) == Ordering::Equal));
            let got = exact(&text) && prop.check(&serde_json::from_str(&text).unwrap()).is_ok();
            prop_assert_eq!(got, want, "{} against {}", text, schema);
        }
    }
}

#[test]
fn named_cases() {
    let limit = json!({"type": "integer", "exclusiveMaximum": 9007199254740993u64});
    let prop = Prop::parse(&limit, "p").unwrap();
    for (text, ok) in [
        ("9007199254740992", true),
        ("9007199254740992.0", true),
        ("9.007199254740992e15", true),
        ("9007199254740993", false),
        ("-0", true),
        ("-0.0", true),
        ("-9223372036854775808", true),
    ] {
        assert!(exact(text), "{text}");
        assert_eq!(
            prop.check(&serde_json::from_str(text).unwrap()).is_ok(),
            ok,
            "{text}"
        );
    }
    for text in [
        "9007199254740993.0",
        "18446744073709551616",
        "0.1000000000000000000001",
        "1e-400",
        "-9223372036854775809",
    ] {
        assert!(!exact(text), "{text}");
    }
    for text in [
        "18446744073709551615",
        "-9223372036854775808",
        "1e20",
        "5e-324",
        "1.7976931348623157e308",
        "0.1",
    ] {
        assert!(exact(text), "{text}");
    }
    let wide = json!({"type": "integer", "minimum": -9223372036854775808i64, "maximum": 18446744073709551615u64});
    let prop = Prop::parse(&wide, "p").unwrap();
    assert!(prop.check(&json!(18446744073709551615u64)).is_ok());
    assert!(prop.check(&json!(-9223372036854775808i64)).is_ok());
    assert!(prop
        .check(&serde_json::from_str("1.8446744073709552e19").unwrap())
        .is_err());
    let choices = json!({"type": "integer", "enum": [9007199254740993u64]});
    let prop = Prop::parse(&choices, "p").unwrap();
    assert!(prop.check(&json!(9007199254740992u64)).is_err());
    assert!(prop.check(&json!(9007199254740993u64)).is_ok());
    assert_eq!(Decimal::parse("1e9223372036854775808"), None);
    assert!(Decimal::parse("-0") == Decimal::parse("0e7"));
}
