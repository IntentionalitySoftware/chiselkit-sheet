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

/// Writes a user input into a cell of a pristine oracle: the register's Excel literal for a listed
/// formula, else the cancellation rewrite (docs/contracts/m9.md §8), else the input itself.
pub fn set_oracle_input(
    model: &mut ironcalc_base::Model,
    sheet: u32,
    row: i32,
    column: i32,
    input: &str,
) -> Result<(), String> {
    set_oracle_input_with(model, sheet, row, column, input, true, true)
}

/// `set_oracle_input` with the register cut (`cut`) and the cancellation rule (`rule`) selectable.
///
/// The rewrite keeps the cell's dynamic-array class, which decides pristine's evaluation order
/// (dynamic anchors first, restarts) and so the sequential RAND stream: the input is written first,
/// and a formula pristine stores as a scalar formula is rewritten as `=@LET(..)` (statically
/// scalar), a dynamic-array one as `=LET(..)` (statically unknown).
pub fn set_oracle_input_with(
    model: &mut ironcalc_base::Model,
    sheet: u32,
    row: i32,
    column: i32,
    input: &str,
    cut: bool,
    rule: bool,
) -> Result<(), String> {
    use ironcalc_base::types::{ArrayKind, Cell};
    if let Some(literal) = oracle_input(input).filter(|_| cut) {
        return model.set_user_input(sheet, row, column, literal.to_owned());
    }
    model.set_user_input(sheet, row, column, input.to_owned())?;
    let Some(rewrite) = cancellation_rewrite(input).filter(|_| rule) else {
        return Ok(());
    };
    let dynamic = matches!(
        model
            .workbook
            .worksheet(sheet)?
            .cell(row, column)
            .as_deref(),
        Some(Cell::ArrayFormula {
            kind: ArrayKind::Dynamic,
            ..
        })
    );
    let rewrite = if dynamic {
        rewrite
    } else {
        format!("=@{}", &rewrite[1..])
    };
    model.set_user_input(sheet, row, column, rewrite)
}

/// Names the rewrite binds; a formula that mentions the prefix is left alone.
const NAME: &str = "_cz";

/// Excel's cancellation to zero (docs/contracts/m9.md §8, CHIS-85 F6). When the final operation
/// of `=L-R` or `=L+R` is a subtraction (addition) of two same-signed (opposite-signed) numbers
/// that LibreOffice's `rtl::math::approxEqual` calls equal, the result is exactly +0; otherwise
/// it is pristine's `L-R`. The rewrite binds each operand once (`(L)*1` coerces exactly as the
/// operator does and reads and draws in the same order), tests the rule with exact `SIGN`
/// arithmetic (pristine's comparison operators have an absolute f64::EPSILON tolerance) and falls
/// back to the pristine difference whenever the rule does not fire, an operand is an array
/// (`TYPE` 64) or any step of the test is an error.
pub fn cancellation_rewrite(input: &str) -> Option<String> {
    let body = input.strip_prefix('=')?;
    if body.to_ascii_lowercase().contains(NAME) {
        return None;
    }
    let (left, op, right) = final_sum(body)?;
    let (combine, other) = if op == '-' {
        ('-', "_czb")
    } else {
        ('+', "-_czb")
    };
    let m = "IF(SIGN(ABS(_cza)-ABS(_czy))<0,ABS(_cza),ABS(_czy))";
    let integer = |x: &str| format!("SIGN(ABS({x})-INT(ABS({x})))=0,SIGN(ABS({x})-2^53)<0");
    Some(format!(
        "=LET(_cza,({left})*1,_czb,({right})*1,_czd,_cza{combine}_czb,\
IF(IFERROR(LET(_czy,{other},AND(TYPE(_cza)<>64,TYPE(_czy)<>64,SIGN(_cza)*SIGN(_czy)=1,\
LET(_czm,{m},_czt,_czm*2^-48,_czu,(\"1E\"&INT(LOG10(_czm)))*5E-15,\
SIGN(IF(SIGN(_czt-_czu)>0,_czt,_czu)-ABS(_cza-_czy))=1),\
NOT(AND({},{})))),FALSE),0,_czd))",
        integer("_cza"),
        integer("_czy"),
    ))
}

/// Splits a formula body (without `=`) at its final operation when that is a binary `+` or `-`:
/// `(left, op, right)`. `None` when the final operation is anything else (a comparison or `&`,
/// which bind looser, a unary operator, `%`, a call, a literal) or the text does not tokenize.
/// Whole-formula parentheses are transparent: `=(0.5-0.4-0.1)` splits like `=0.5-0.4-0.1`.
/// Like IronCalc, a formula missing only its last `)` is read with one appended.
pub fn final_sum(body: &str) -> Option<(String, char, String)> {
    let scan = scan(body)?;
    if scan.open == 1 {
        return final_sum(&format!("{body})"));
    }
    if let Some((start, end)) = scan.wrapped {
        return final_sum(&body[start + 1..end]);
    }
    let k = scan.last?;
    let (left, right) = (&body[..k], &body[k + 1..]);
    if left.trim().is_empty() || right.trim().is_empty() {
        return None;
    }
    Some((
        left.to_owned(),
        body.as_bytes()[k] as char,
        right.to_owned(),
    ))
}

struct Scan {
    /// Unclosed `(` at the end (any other unclosed bracket or string is refused).
    open: usize,
    /// The whole text is one parenthesized group: its `(` and `)` byte offsets.
    wrapped: Option<(usize, usize)>,
    /// The last top-level binary `+` or `-`.
    last: Option<usize>,
}

const ERRORS: [&str; 12] = [
    "#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A", "#SPILL!", "#CALC!",
    "#CIRC!", "#ERROR!", "#N/IMPL!",
];

fn identifier(c: u8) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b'$' | b'\\' | b'?') || c >= 0x80
}

fn scan(text: &str) -> Option<Scan> {
    let b = text.as_bytes();
    let mut stack: Vec<u8> = Vec::new();
    let mut operand_end = false;
    let mut last = None;
    let mut top_tokens = 0;
    let mut group: Option<(usize, usize)> = None;
    let mut i = 0;
    while i < b.len() {
        let c = b[i];
        let top = stack.is_empty();
        match c {
            b'"' | b'\'' => {
                i += 1;
                loop {
                    match b.get(i) {
                        None => return None,
                        Some(&q) if q == c && b.get(i + 1) == Some(&c) => i += 2,
                        Some(&q) if q == c => break,
                        Some(_) => i += 1,
                    }
                }
                if top {
                    top_tokens += 1;
                    operand_end = true;
                }
            }
            b'(' | b'{' | b'[' => {
                if top {
                    top_tokens += 1;
                    if c == b'(' && top_tokens == 1 {
                        group = Some((i, 0));
                    }
                }
                stack.push(c);
            }
            b')' | b'}' | b']' => {
                let want = match c {
                    b')' => b'(',
                    b'}' => b'{',
                    _ => b'[',
                };
                if stack.pop() != Some(want) {
                    return None;
                }
                if stack.is_empty() {
                    operand_end = true;
                    if let Some((start, 0)) = group {
                        group = Some((start, i));
                    }
                }
            }
            _ if !top => {}
            b' ' | b'\t' | b'\r' | b'\n' => {}
            b'=' | b'<' | b'>' | b'&' | b',' | b';' => return None,
            b'+' | b'-' => {
                top_tokens += 1;
                if operand_end {
                    last = Some(i);
                }
                operand_end = false;
            }
            b'%' => {
                top_tokens += 1;
                operand_end = true;
            }
            b'#' if operand_end && !b[i - 1].is_ascii_whitespace() => top_tokens += 1,
            b'#' => {
                let rest = text[i..].to_ascii_uppercase();
                let e = ERRORS.iter().find(|e| rest.starts_with(*e))?;
                i += e.len();
                top_tokens += 1;
                operand_end = true;
                continue;
            }
            b'*' | b'/' | b'^' | b'@' | b':' | b'!' => {
                top_tokens += 1;
                operand_end = false;
            }
            _ if identifier(c) => {
                let start = i;
                while i < b.len() && (identifier(b[i]) || matches!(b[i], b'!' | b':')) {
                    let mantissa = &b[start..i];
                    if mantissa.iter().all(|d| d.is_ascii_digit() || *d == b'.')
                        && mantissa.iter().any(u8::is_ascii_digit)
                        && matches!(b[i], b'e' | b'E')
                        && matches!(b.get(i + 1), Some(b'+' | b'-'))
                        && b.get(i + 2).is_some_and(u8::is_ascii_digit)
                    {
                        i += 2;
                    }
                    i += 1;
                }
                top_tokens += 1;
                operand_end = true;
                continue;
            }
            _ => return None,
        }
        i += 1;
    }
    if stack.len() > 1 || stack.iter().any(|&c| c != b'(') {
        return None;
    }
    let wrapped = group.filter(|&(_, end)| {
        stack.is_empty() && top_tokens == 1 && end == text.trim_end().len() - 1
    });
    Some(Scan {
        open: stack.len(),
        wrapped,
        last,
    })
}

/// Minimal JSON reader for the generated register (no new dependencies in the oracle crates).
pub fn parse(text: &str) -> Json {
    let mut p = Parser {
        s: text.as_bytes(),
        i: 0,
    };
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
        assert!(
            self.eat(b),
            "register: expected {:?} at byte {}",
            b as char,
            self.i
        );
    }

    fn literal(&mut self, word: &str, value: Json) -> Json {
        assert!(
            self.s[self.i..].starts_with(word.as_bytes()),
            "register: bad literal at byte {}",
            self.i
        );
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
                    && matches!(
                        self.s[self.i],
                        b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9'
                    )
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
        assert_eq!(
            self.s[self.i], b'"',
            "register: expected a string at byte {}",
            self.i
        );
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
                        assert!(
                            self.s[self.i..].starts_with(b"\\u"),
                            "register: lone surrogate"
                        );
                        self.i += 2;
                        let lo = self.hex4();
                        assert!(
                            (0xdc00..0xe000).contains(&lo),
                            "register: bad surrogate pair"
                        );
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
