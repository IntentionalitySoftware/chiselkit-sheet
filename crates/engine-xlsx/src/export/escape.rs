// Taken from :

// https://docs.rs/xml-rs/latest/src/xml/escape.rs.html#1-125

//! Contains functions for performing XML special characters escaping.

use std::borrow::Cow;

fn escape_char(c: char) -> Option<&'static str> {
    match c {
        '<' => Some("&lt;"),
        '>' => Some("&gt;"),
        '"' => Some("&quot;"),
        '\'' => Some("&apos;"),
        '&' => Some("&amp;"),
        '\t' => Some("&#x9;"),
        '\n' => Some("&#xA;"),
        '\r' => Some("&#xD;"),
        _ => None,
    }
}

pub(super) fn forbidden_in_xml(c: char) -> bool {
    matches!(c, '\0'..='\x08' | '\x0B' | '\x0C' | '\x0E'..='\x1F' | '\u{FFFE}' | '\u{FFFF}')
}

fn starts_xlsx_escape_pattern(s: &str) -> bool {
    s.len() >= 7
        && s.starts_with("_x")
        && s.as_bytes()[2..6].iter().all(u8::is_ascii_hexdigit)
        && s[6..].starts_with(|c| c == '_' || forbidden_in_xml(c))
}

/// Spreadsheet strings include `_xHHHH_` escapes in addition to XML entities.
pub fn escape_xml(s: &'_ str) -> Cow<'_, str> {
    escape(s, true)
}

/// Formula source and ordinary XML fields do not decode spreadsheet escapes.
pub(super) fn escape_xml_only(s: &str) -> Cow<'_, str> {
    escape(s, false)
}

fn escape(s: &str, spreadsheet: bool) -> Cow<'_, str> {
    let mut result = String::new();
    let mut start = 0;
    for (i, c) in s.char_indices() {
        let entity = escape_char(c);
        let control = spreadsheet && forbidden_in_xml(c);
        let literal = spreadsheet && c == '_' && starts_xlsx_escape_pattern(&s[i..]);
        if !control && !literal && entity.is_none() {
            continue;
        }
        if start == 0 {
            result.reserve(s.len() + 8);
        }
        result.push_str(&s[start..i]);
        if control {
            result.push_str(&format!("_x{:04X}_", c as u32));
        } else if literal {
            result.push_str("_x005F_");
        } else if let Some(esc) = entity {
            result.push_str(esc);
        }
        start = i + c.len_utf8();
    }
    if start == 0 {
        return Cow::Borrowed(s);
    }
    result.push_str(&s[start..]);
    Cow::Owned(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::import::shared_strings::decode_xlsx_escapes;

    fn roundtrip(s: &str) -> String {
        decode_xlsx_escapes(&escape_xml(s))
    }

    // --- export output ---

    #[test]
    fn test_control_chars_encoded() {
        assert_eq!(escape_xml("\x01").as_ref(), "_x0001_");
        assert_eq!(escape_xml("\x0B").as_ref(), "_x000B_");
        assert_eq!(escape_xml("\x1F").as_ref(), "_x001F_");
        assert_eq!(escape_xml("\x00").as_ref(), "_x0000_");
    }

    #[test]
    fn test_literal_escape_sequence_encoded() {
        // A literal _xHHHH_ in the source has its underscore escaped to _x005F_
        assert_eq!(escape_xml("_x0001_").as_ref(), "_x005F_x0001_");
        assert_eq!(escape_xml("_x005F_").as_ref(), "_x005F_x005F_");
    }

    #[test]
    fn test_plain_underscore_not_encoded() {
        assert_eq!(escape_xml("_hello").as_ref(), "_hello");
        assert_eq!(escape_xml("a_b").as_ref(), "a_b");
        assert_eq!(escape_xml("_x").as_ref(), "_x");
    }

    // --- roundtrip ---

    #[test]
    fn test_control_chars_roundtrip() {
        assert_eq!(roundtrip("\x00"), "\x00");
        assert_eq!(roundtrip("\x01"), "\x01");
        assert_eq!(roundtrip("\x1F"), "\x1F");
        assert_eq!(roundtrip("\x0B"), "\x0B");
    }

    #[test]
    fn test_literal_escape_sequence_roundtrip() {
        assert_eq!(roundtrip("_x0001_"), "_x0001_");
        assert_eq!(roundtrip("_x005F_"), "_x005F_");
        assert_eq!(roundtrip("hello _x0001_ world"), "hello _x0001_ world");
    }

    #[test]
    fn test_plain_underscore_roundtrip() {
        assert_eq!(roundtrip("_hello"), "_hello");
        assert_eq!(roundtrip("a_b"), "a_b");
        assert_eq!(roundtrip("_x"), "_x");
    }

    #[test]
    fn adjacent_escapes_do_not_complete_a_literal_prefix() {
        for cp in 0..=u16::MAX {
            let prefix = format!("_x{cp:04X}");
            for suffix in ["\0", "\u{ffff}", "_x005F_"] {
                let s = format!("{prefix}{suffix}");
                assert_eq!(roundtrip(&s), s);
            }
            let literal = format!("{prefix}_");
            assert_eq!(escape_xml_only(&literal), literal);
            assert_eq!(roundtrip(&literal), literal);
        }
    }
}
