//! M9 Excel deviation register for the pristine oracles (docs: tests/m9/excel_deviations.toml).
//!
//! The JSON sibling is generated from the TOML by tests/m9/register.py, which checks they agree.
//! A listed formula is an oracle-side cut: the oracle receives the Excel value as a formula-shaped
//! literal instead, and pristine IronCalc grades everything downstream. Candidates get the input.
#![allow(dead_code)]

use std::sync::OnceLock;

pub const SOURCE: &str = include_str!("../../tests/m9/excel_deviations.json");

#[derive(Clone, Debug, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    Number(String),
    Str(String),
    Array(Vec<Json>),
    Object(Vec<(String, Json)>),
}

impl Json {
    pub fn get(&self, key: &str) -> Option<&Json> {
        match self {
            Json::Object(fields) => fields.iter().find(|(k, _)| k == key).map(|(_, v)| v),
            _ => None,
        }
    }

    pub fn str(&self) -> &str {
        match self {
            Json::Str(s) => s,
            other => panic!("register: expected a string, got {other:?}"),
        }
    }

    pub fn array(&self) -> &[Json] {
        match self {
            Json::Array(items) => items,
            other => panic!("register: expected an array, got {other:?}"),
        }
    }
}

#[derive(Debug)]
pub struct Deviation {
    pub id: String,
    pub formula: String,
    pub cells: Vec<(String, String)>,
    pub excel: Json,
    pub excel_also: Vec<Json>,
    pub oracle_input: String,
}

pub fn deviations() -> &'static [Deviation] {
    static REGISTER: OnceLock<Vec<Deviation>> = OnceLock::new();
    REGISTER.get_or_init(|| {
        let doc = parse(SOURCE);
        doc.get("deviation")
            .expect("register: no deviation list")
            .array()
            .iter()
            .map(|e| {
                let field = |k: &str| e.get(k).unwrap_or_else(|| panic!("register: missing {k}"));
                let cells = match field("cells") {
                    Json::Object(cells) => cells
                        .iter()
                        .map(|(k, v)| (k.clone(), v.str().to_owned()))
                        .collect(),
                    other => panic!("register: cells must be an object, got {other:?}"),
                };
                Deviation {
                    id: field("id").str().to_owned(),
                    formula: field("formula").str().to_owned(),
                    cells,
                    excel: field("excel").clone(),
                    excel_also: field("excel_also").array().to_vec(),
                    oracle_input: field("oracle_input").str().to_owned(),
                }
            })
            .collect()
    })
}

/// The oracle-side input for a user input: the Excel literal when the trimmed input is a listed formula.
pub fn oracle_input(input: &str) -> Option<&'static str> {
    let input = input.trim();
    deviations()
        .iter()
        .find(|d| d.formula == input)
        .map(|d| d.oracle_input.as_str())
}

/// Minimal JSON reader for the generated register (no new dependencies in the oracle crates).
pub fn parse(text: &str) -> Json {
    let mut p = Parser { s: text.as_bytes(), i: 0 };
    let value = p.value();
    p.ws();
    assert_eq!(p.i, p.s.len(), "register: trailing JSON");
    value
}

struct Parser<'a> {
    s: &'a [u8],
    i: usize,
}

impl Parser<'_> {
    fn ws(&mut self) {
        while self.i < self.s.len() && matches!(self.s[self.i], b' ' | b'\n' | b'\r' | b'\t') {
            self.i += 1;
        }
    }

    fn eat(&mut self, b: u8) -> bool {
        self.ws();
        if self.s.get(self.i) == Some(&b) {
            self.i += 1;
            true
        } else {
            false
        }
    }

    fn expect(&mut self, b: u8) {
        assert!(self.eat(b), "register: expected {:?} at byte {}", b as char, self.i);
    }

    fn literal(&mut self, word: &str, value: Json) -> Json {
        assert!(self.s[self.i..].starts_with(word.as_bytes()), "register: bad literal at byte {}", self.i);
        self.i += word.len();
        value
    }

    fn value(&mut self) -> Json {
        self.ws();
        match self.s.get(self.i).copied() {
            Some(b'{') => {
                self.i += 1;
                let mut fields = Vec::new();
                if !self.eat(b'}') {
                    loop {
                        self.ws();
                        let key = self.string();
                        self.expect(b':');
                        fields.push((key, self.value()));
                        if !self.eat(b',') {
                            self.expect(b'}');
                            break;
                        }
                    }
                }
                Json::Object(fields)
            }
            Some(b'[') => {
                self.i += 1;
                let mut items = Vec::new();
                if !self.eat(b']') {
                    loop {
                        items.push(self.value());
                        if !self.eat(b',') {
                            self.expect(b']');
                            break;
                        }
                    }
                }
                Json::Array(items)
            }
            Some(b'"') => Json::Str(self.string()),
            Some(b't') => self.literal("true", Json::Bool(true)),
            Some(b'f') => self.literal("false", Json::Bool(false)),
            Some(b'n') => self.literal("null", Json::Null),
            Some(b'-' | b'0'..=b'9') => {
                let start = self.i;
                while self.i < self.s.len()
                    && matches!(self.s[self.i], b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9')
                {
                    self.i += 1;
                }
                Json::Number(String::from_utf8(self.s[start..self.i].to_vec()).unwrap())
            }
            other => panic!("register: unexpected {other:?} at byte {}", self.i),
        }
    }

    fn hex4(&mut self) -> u32 {
        let digits = std::str::from_utf8(&self.s[self.i..self.i + 4]).unwrap();
        self.i += 4;
        u32::from_str_radix(digits, 16).expect("register: bad \\u escape")
    }

    fn string(&mut self) -> String {
        assert_eq!(self.s[self.i], b'"', "register: expected a string at byte {}", self.i);
        self.i += 1;
        let mut out = String::new();
        loop {
            let start = self.i;
            while !matches!(self.s[self.i], b'"' | b'\\') {
                self.i += 1;
            }
            out.push_str(std::str::from_utf8(&self.s[start..self.i]).unwrap());
            let b = self.s[self.i];
            self.i += 1;
            if b == b'"' {
                return out;
            }
            let e = self.s[self.i];
            self.i += 1;
            out.push(match e {
                b'"' => '"',
                b'\\' => '\\',
                b'/' => '/',
                b'b' => '\u{8}',
                b'f' => '\u{c}',
                b'n' => '\n',
                b'r' => '\r',
                b't' => '\t',
                b'u' => {
                    let hi = self.hex4();
                    let code = if (0xd800..0xdc00).contains(&hi) {
                        assert!(self.s[self.i..].starts_with(b"\\u"), "register: lone surrogate");
                        self.i += 2;
                        let lo = self.hex4();
                        assert!((0xdc00..0xe000).contains(&lo), "register: bad surrogate pair");
                        0x10000 + ((hi - 0xd800) << 10) + (lo - 0xdc00)
                    } else {
                        hi
                    };
                    char::from_u32(code).expect("register: bad code point")
                }
                other => panic!("register: bad escape \\{}", other as char),
            });
        }
    }
}
