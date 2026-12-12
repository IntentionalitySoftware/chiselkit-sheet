//! An RFC 8259 grammar check that, unlike serde_json, accepts lone surrogate
//! escapes, numbers beyond f64 and any nesting depth, and keeps the raw text of
//! the top-level `id` and `method` members. It is iterative, so its stack is
//! bounded for any input.

/// The raw text of the top-level members a reply needs.
pub(crate) struct Members<'a> {
    pub id: Option<&'a [u8]>,
    pub method: Option<&'a [u8]>,
}

struct Cursor<'a> {
    s: &'a [u8],
    i: usize,
}

impl<'a> Cursor<'a> {
    fn ws(&mut self) {
        while matches!(self.s.get(self.i), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.i += 1;
        }
    }

    fn peek(&self) -> Option<u8> {
        self.s.get(self.i).copied()
    }

    fn eat(&mut self, byte: u8) -> bool {
        if self.peek() == Some(byte) {
            self.i += 1;
            true
        } else {
            false
        }
    }

    fn digits(&mut self) -> bool {
        let start = self.i;
        while self.peek().is_some_and(|c| c.is_ascii_digit()) {
            self.i += 1;
        }
        self.i > start
    }

    fn string(&mut self) -> Option<&'a [u8]> {
        let start = self.i;
        if !self.eat(b'"') {
            return None;
        }
        loop {
            match self.peek()? {
                b'"' => {
                    self.i += 1;
                    return Some(&self.s[start..self.i]);
                }
                b'\\' => {
                    self.i += 1;
                    match self.peek()? {
                        b'"' | b'\\' | b'/' | b'b' | b'f' | b'n' | b'r' | b't' => self.i += 1,
                        b'u' => {
                            self.i += 1;
                            for _ in 0..4 {
                                if !self.peek()?.is_ascii_hexdigit() {
                                    return None;
                                }
                                self.i += 1;
                            }
                        }
                        _ => return None,
                    }
                }
                c if c < 0x20 => return None,
                _ => self.i += 1,
            }
        }
    }

    fn number(&mut self) -> bool {
        self.eat(b'-');
        if !self.eat(b'0')
            && !(self.peek().is_some_and(|c| (b'1'..=b'9').contains(&c)) && self.digits())
        {
            return false;
        }
        if self.eat(b'.') && !self.digits() {
            return false;
        }
        if self.eat(b'e') || self.eat(b'E') {
            if !self.eat(b'+') {
                self.eat(b'-');
            }
            if !self.digits() {
                return false;
            }
        }
        true
    }

    fn literal(&mut self) -> bool {
        for word in [&b"true"[..], b"false", b"null"] {
            if self.s[self.i..].starts_with(word) {
                self.i += word.len();
                return true;
            }
        }
        false
    }
}

/// `None` when `text` is not one JSON value; `Some(None)` when it is one
/// that is not an object; otherwise the object's raw `id` and `method`. A
/// member whose value is an object or array is reported as `[]`.
pub(crate) fn top_level(text: &[u8]) -> Option<Option<Members<'_>>> {
    std::str::from_utf8(text).ok()?;
    let mut c = Cursor { s: text, i: 0 };
    let mut stack: Vec<u8> = Vec::new();
    let mut members = Members {
        id: None,
        method: None,
    };
    let mut key: Option<&[u8]> = None;
    c.ws();
    let is_object = c.peek() == Some(b'{');
    loop {
        // One value starts here.
        c.ws();
        let member = stack.len() == 1 && stack[0] == b'{';
        let start = c.i;
        let mut opened = false;
        match c.peek()? {
            b'{' => {
                c.i += 1;
                stack.push(b'{');
                opened = true;
            }
            b'[' => {
                c.i += 1;
                stack.push(b'[');
                opened = true;
            }
            b'"' => {
                c.string()?;
            }
            b'-' | b'0'..=b'9' => {
                if !c.number() {
                    return None;
                }
            }
            _ => {
                if !c.literal() {
                    return None;
                }
            }
        }
        if member {
            let value = if opened {
                &b"[]"[..]
            } else {
                &text[start..c.i]
            };
            record(&mut members, key.take()?, value);
        }
        if opened {
            c.ws();
            let close = if stack.last() == Some(&b'{') {
                b'}'
            } else {
                b']'
            };
            if !c.eat(close) {
                if close == b'}' {
                    let k = member_key(&mut c)?;
                    if stack.len() == 1 {
                        key = Some(k);
                    }
                }
                continue;
            }
            stack.pop();
        }
        // The value is complete: close containers until the next value.
        loop {
            let Some(&top) = stack.last() else {
                c.ws();
                return (c.i == text.len()).then_some(is_object.then_some(members));
            };
            c.ws();
            if c.eat(b',') {
                if top == b'{' {
                    let k = member_key(&mut c)?;
                    if stack.len() == 1 {
                        key = Some(k);
                    }
                }
                break;
            }
            if !c.eat(if top == b'{' { b'}' } else { b']' }) {
                return None;
            }
            stack.pop();
        }
    }
}

fn member_key<'a>(c: &mut Cursor<'a>) -> Option<&'a [u8]> {
    c.ws();
    let key = c.string()?;
    c.ws();
    c.eat(b':').then_some(key)
}

fn record<'a>(members: &mut Members<'a>, key: &[u8], value: &'a [u8]) {
    match serde_json::from_slice::<String>(key).as_deref() {
        Ok("id") => members.id = Some(value),
        Ok("method") => members.method = Some(value),
        _ => {}
    }
}
