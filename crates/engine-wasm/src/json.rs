//! The JSON of the ABI, by hand: a small reader for requests and a writer
//! for responses. Dropping a general serializer keeps the core artifacts
//! within their size ceilings; the shapes are fixed by the ABI.

use engine_core::{CellChange, CellValue, Edit, MutationDiff};

/// A parsed JSON value. Numbers keep their text, read exactly on demand.
#[derive(Debug, PartialEq)]
pub enum Json {
    Null,
    Bool(bool),
    Number(String),
    Str(String),
    Array(Vec<Json>),
    Object(Vec<(String, Json)>),
}

/// Nesting a request may use; the ABI's requests nest four levels.
const MAX_DEPTH: usize = 32;

pub fn parse(text: &str) -> Result<Json, String> {
    let mut p = Reader {
        bytes: text.as_bytes(),
        at: 0,
    };
    let value = p.value(0)?;
    p.space();
    if p.at != p.bytes.len() {
        return Err(p.fail("trailing characters"));
    }
    Ok(value)
}

struct Reader<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl Reader<'_> {
    fn fail(&self, what: &str) -> String {
        format!("invalid JSON request at byte {}: {what}", self.at)
    }

    fn space(&mut self) {
        while let Some(b' ' | b'\t' | b'\n' | b'\r') = self.bytes.get(self.at) {
            self.at += 1;
        }
    }

    fn eat(&mut self, byte: u8) -> bool {
        self.space();
        if self.bytes.get(self.at) == Some(&byte) {
            self.at += 1;
            true
        } else {
            false
        }
    }

    fn literal(&mut self, word: &str, value: Json) -> Result<Json, String> {
        if self.bytes[self.at..].starts_with(word.as_bytes()) {
            self.at += word.len();
            Ok(value)
        } else {
            Err(self.fail("unexpected token"))
        }
    }

    fn value(&mut self, depth: usize) -> Result<Json, String> {
        if depth > MAX_DEPTH {
            return Err(self.fail("nested too deeply"));
        }
        self.space();
        match self.bytes.get(self.at) {
            Some(b'n') => self.literal("null", Json::Null),
            Some(b't') => self.literal("true", Json::Bool(true)),
            Some(b'f') => self.literal("false", Json::Bool(false)),
            Some(b'"') => self.string().map(Json::Str),
            Some(b'[') => {
                self.at += 1;
                let mut items = Vec::new();
                if self.eat(b']') {
                    return Ok(Json::Array(items));
                }
                loop {
                    items.push(self.value(depth + 1)?);
                    if self.eat(b']') {
                        return Ok(Json::Array(items));
                    }
                    if !self.eat(b',') {
                        return Err(self.fail("expected , or ]"));
                    }
                }
            }
            Some(b'{') => {
                self.at += 1;
                let mut fields = Vec::new();
                if self.eat(b'}') {
                    return Ok(Json::Object(fields));
                }
                loop {
                    self.space();
                    let key = self.string()?;
                    if !self.eat(b':') {
                        return Err(self.fail("expected :"));
                    }
                    fields.push((key, self.value(depth + 1)?));
                    if self.eat(b'}') {
                        return Ok(Json::Object(fields));
                    }
                    if !self.eat(b',') {
                        return Err(self.fail("expected , or }"));
                    }
                }
            }
            Some(b'-' | b'0'..=b'9') => {
                let start = self.at;
                while let Some(b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9') =
                    self.bytes.get(self.at)
                {
                    self.at += 1;
                }
                let text = std::str::from_utf8(&self.bytes[start..self.at]).unwrap_or("");
                Ok(Json::Number(text.to_string()))
            }
            _ => Err(self.fail("expected a value")),
        }
    }

    fn hex4(&mut self) -> Result<u32, String> {
        let digits = self
            .bytes
            .get(self.at..self.at + 4)
            .and_then(|d| std::str::from_utf8(d).ok())
            .and_then(|d| u32::from_str_radix(d, 16).ok())
            .ok_or_else(|| self.fail("bad \\u escape"))?;
        self.at += 4;
        Ok(digits)
    }

    fn string(&mut self) -> Result<String, String> {
        if self.bytes.get(self.at) != Some(&b'"') {
            return Err(self.fail("expected a string"));
        }
        self.at += 1;
        let mut out: Vec<u8> = Vec::new();
        loop {
            let Some(&b) = self.bytes.get(self.at) else {
                return Err(self.fail("unterminated string"));
            };
            self.at += 1;
            match b {
                b'"' => break,
                b'\\' => {
                    let Some(&e) = self.bytes.get(self.at) else {
                        return Err(self.fail("unterminated escape"));
                    };
                    self.at += 1;
                    let c = match e {
                        b'"' => '"',
                        b'\\' => '\\',
                        b'/' => '/',
                        b'b' => '\u{8}',
                        b'f' => '\u{c}',
                        b'n' => '\n',
                        b'r' => '\r',
                        b't' => '\t',
                        b'u' => {
                            let high = self.hex4()?;
                            let code = if (0xD800..0xDC00).contains(&high) {
                                if self.bytes.get(self.at..self.at + 2) != Some(b"\\u") {
                                    return Err(self.fail("lone surrogate"));
                                }
                                self.at += 2;
                                let low = self.hex4()?;
                                if !(0xDC00..0xE000).contains(&low) {
                                    return Err(self.fail("lone surrogate"));
                                }
                                0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00)
                            } else {
                                high
                            };
                            char::from_u32(code).ok_or_else(|| self.fail("lone surrogate"))?
                        }
                        _ => return Err(self.fail("bad escape")),
                    };
                    let mut buf = [0u8; 4];
                    out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
                }
                0x00..=0x1f => return Err(self.fail("control character in string")),
                _ => out.push(b),
            }
        }
        String::from_utf8(out).map_err(|_| self.fail("invalid UTF-8"))
    }
}

impl Json {
    pub fn field(&self, name: &str) -> Option<&Json> {
        match self {
            Json::Object(fields) => fields.iter().find(|(k, _)| k == name).map(|(_, v)| v),
            _ => None,
        }
    }

    fn integer<T: std::str::FromStr>(&self, name: &str) -> Result<T, String> {
        match self.field(name) {
            Some(Json::Number(text)) => text
                .parse()
                .map_err(|_| format!("{name}: {text} is not an integer in range")),
            _ => Err(format!("missing integer field {name}")),
        }
    }

    fn text(&self, name: &str) -> Result<String, String> {
        match self.field(name) {
            Some(Json::Str(s)) => Ok(s.clone()),
            _ => Err(format!("missing string field {name}")),
        }
    }

    pub fn array(&self, name: &str) -> Result<&[Json], String> {
        match self.field(name) {
            Some(Json::Array(items)) => Ok(items),
            _ => Err(format!("missing array field {name}")),
        }
    }
}

/// One batch of the request.
pub struct Batch {
    pub ops: Vec<Edit>,
    pub clock_ms: i64,
    pub seed: u64,
}

/// The batches of a request `{"batches":[{"ops":[...],"clock_ms":n,"seed":n}]}`.
pub fn batches(request: &Json) -> Result<Vec<Batch>, String> {
    request
        .array("batches")?
        .iter()
        .map(|b| {
            let ops = b
                .array("ops")?
                .iter()
                .map(|op| match op.field("op") {
                    Some(Json::Str(kind)) if kind == "set" => Ok(Edit::Set {
                        sheet_id: op.integer("sheet_id")?,
                        row: op.integer("row")?,
                        col: op.integer("col")?,
                        input: op.text("input")?,
                    }),
                    Some(Json::Str(kind)) if kind == "add_sheet" => Ok(Edit::AddSheet {
                        sheet_id: op.integer("sheet_id")?,
                        name: op.text("name")?,
                    }),
                    _ => Err("unknown op".to_string()),
                })
                .collect::<Result<_, String>>()?;
            Ok(Batch {
                ops,
                clock_ms: b.integer("clock_ms")?,
                seed: b.integer("seed")?,
            })
        })
        .collect()
}

/// Appends `s` as a JSON string, escaped as serde_json does.
pub fn string(out: &mut String, s: &str) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                out.push_str("\\u00");
                out.push(char::from_digit(c as u32 >> 4, 16).unwrap_or('0'));
                out.push(char::from_digit(c as u32 & 15, 16).unwrap_or('0'));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// Appends the M2 tagged value encoding.
pub fn value(out: &mut String, v: &CellValue) {
    match v {
        CellValue::Blank => out.push_str("[\"blank\"]"),
        CellValue::Number(n) => {
            out.push_str("[\"number\",\"");
            out.push_str(&format!("{:016x}", n.to_bits()));
            out.push_str("\"]");
        }
        CellValue::Text(s) => {
            out.push_str("[\"text\",");
            string(out, s);
            out.push(']');
        }
        CellValue::Boolean(b) => out.push_str(if *b {
            "[\"boolean\",true]"
        } else {
            "[\"boolean\",false]"
        }),
        CellValue::Error(e) => {
            out.push_str("[\"error\",");
            string(out, e);
            out.push(']');
        }
    }
}

fn changes(out: &mut String, list: &[CellChange]) {
    out.push('[');
    for (i, c) in list.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push_str(&format!(
            "{{\"sheet_id\":{},\"row\":{},\"col\":{},\"before\":",
            c.sheet_id, c.row, c.col
        ));
        value(out, &c.before);
        out.push_str(",\"after\":");
        value(out, &c.after);
        out.push_str(",\"formula_hash\":");
        match &c.formula_hash {
            Some(h) => string(out, h),
            None => out.push_str("null"),
        }
        out.push('}');
    }
    out.push(']');
}

/// Appends `{"Ok":MutationDiff}` or `{"Err":message}`.
pub fn outcome(out: &mut String, result: &Result<MutationDiff, String>) {
    match result {
        Ok(d) => {
            out.push_str(&format!("{{\"Ok\":{{\"tx_id\":{},\"changed_inputs\":", d.tx_id));
            changes(out, &d.changed_inputs);
            out.push_str(",\"recomputed_dependents\":");
            changes(out, &d.recomputed_dependents);
            out.push_str("}}");
        }
        Err(e) => {
            out.push_str("{\"Err\":");
            string(out, e);
            out.push('}');
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_requests() {
        let r = parse(
            r#" {"batches":[{"ops":[{"op":"add_sheet","sheet_id":19,"name":"O\"t\u00e9\ud83d\ude00"},
            {"op":"set","sheet_id":1,"row":2,"col":3,"input":"=1/0","extra":[1,{"x":null}]}],
            "clock_ms":-1711846800000,"seed":9223372036854775807}]} "#,
        )
        .unwrap();
        let b = batches(&r).unwrap();
        assert_eq!(b[0].seed, i64::MAX as u64);
        assert_eq!(b[0].clock_ms, -1711846800000);
        assert_eq!(
            b[0].ops,
            vec![
                Edit::AddSheet {
                    sheet_id: 19,
                    name: "O\"té😀".into()
                },
                Edit::Set {
                    sheet_id: 1,
                    row: 2,
                    col: 3,
                    input: "=1/0".into()
                }
            ]
        );
        assert!(parse("[").is_err());
        assert!(parse(&"[".repeat(100)).is_err());
        assert!(batches(&parse(r#"{"batches":[{"ops":[],"clock_ms":1.5,"seed":0}]}"#).unwrap()).is_err());
    }

    #[test]
    fn writes_like_serde_json() {
        let mut out = String::new();
        string(&mut out, "a\"b\\c\n\u{1}é");
        assert_eq!(out, serde_json::to_string("a\"b\\c\n\u{1}é").unwrap());
        let diff = MutationDiff {
            tx_id: 3,
            changed_inputs: vec![CellChange {
                sheet_id: 1,
                row: 2,
                col: 3,
                before: CellValue::Blank,
                after: CellValue::Number(0.5),
                formula_hash: Some("00ff".into()),
            }],
            recomputed_dependents: vec![CellChange {
                sheet_id: 7,
                row: 1,
                col: 1,
                before: CellValue::Text("x".into()),
                after: CellValue::Error("#CIRC!".into()),
                formula_hash: None,
            }],
        };
        for result in [Ok(diff), Err("bad \"input\"".to_string())] {
            let mut out = String::new();
            outcome(&mut out, &result);
            assert_eq!(out, serde_json::to_string(&result).unwrap());
        }
    }
}
