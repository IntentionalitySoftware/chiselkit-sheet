//! Session ABI 1 and its base-plus-journal format. The host owns persistence.

use std::collections::BTreeMap;
#[cfg(feature = "xlsx_io")]
use std::io::Cursor;

use engine_core::{session::Definition, CellChange, MutationDiff, Workbook};
#[cfg(feature = "xlsx_io")]
use ironcalc::{
    export::save_xlsx_to_writer_with_calc,
    import::{load_calc_properties_from_xlsx_bytes, load_from_xlsx_bytes, CalcProperties},
};
#[cfg(not(feature = "xlsx_io"))]
#[derive(Default)]
struct CalcProperties;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

#[cfg(all(test, feature = "xlsx_io"))]
mod binding_property;

pub const SESSION_ABI: u32 = 1;
const REPLAY_VERSION: u32 = 1;
const INVALID: &str = "InvalidRequest";
/// Excel's cell text limit, in UTF-16 code units.
const MAX_CELL_TEXT: usize = 32_767;
/// The largest delta JSON one apply may commit (4 MiB).
const MAX_DELTA: usize = 4 * 1024 * 1024;
type Result<T> = std::result::Result<T, &'static str>;

#[derive(Default)]
pub struct Sessions {
    next: u64,
    books: BTreeMap<String, Session>,
}

struct Session {
    book: Workbook,
    base_id: String,
    /// The calculation settings of the opened file, written back on export.
    calc: CalcProperties,
}

fn text<'a>(object: &'a Value, key: &str) -> Result<&'a str> {
    object[key].as_str().ok_or(INVALID)
}

fn host(request: &Value) -> Result<(i64, u64)> {
    let clock = text(request, "clock_ms")?;
    let seed = text(request, "seed")?;
    let ms = clock.parse::<i64>().map_err(|_| "InvalidHost")?;
    let bits = seed.parse::<u64>().map_err(|_| "InvalidHost")?;
    if ms.to_string() != clock || bits.to_string() != seed || bits > i64::MAX as u64 {
        return Err("InvalidHost");
    }
    Ok((ms, bits))
}

fn replay_header(record: &Value, tx: u64) -> Result<()> {
    if record["version"].as_u64().ok_or(INVALID)? != REPLAY_VERSION as u64 {
        return Err("ReplayVersion");
    }
    if text(record, "tx_id")? != tx.to_string() {
        return Err("ReplaySequence");
    }
    Ok(())
}

fn engine_error(message: &str, fallback: &'static str) -> &'static str {
    if message.starts_with("FormulaNestingExceeded") {
        "FormulaNestingExceeded"
    } else {
        fallback
    }
}

fn ok(payload: Value) -> Vec<u8> {
    let mut response = Value::Object(Default::default());
    response["ok"] = payload;
    response.to_string().into_bytes()
}

macro_rules! json_to {
    ($out:expr, $value:expr) => {
        serde_json::to_writer($out, $value).map_err(|_| INVALID)
    };
}

/// An apply's response, written straight to JSON (a diff at the 1E6-cell
/// cap is too large to build as a `Value` first). The bytes equal
/// `ok(json!({"diff":..., "delta":...}))`: keys in sorted order, compact.
fn applied(diff: &MutationDiff, base_id: &str, request: &Value) -> Result<Vec<u8>> {
    let tx = diff.tx_id.to_string();
    let mut out = Vec::new();
    out.extend_from_slice(br#"{"ok":{"delta":{"base_id":"#);
    json_to!(&mut out, base_id)?;
    out.extend_from_slice(br#","clock_ms":"#);
    json_to!(&mut out, &request["clock_ms"])?;
    out.extend_from_slice(br#","edits":"#);
    json_to!(&mut out, &request["edits"])?;
    out.extend_from_slice(br#","seed":"#);
    json_to!(&mut out, &request["seed"])?;
    out.extend_from_slice(br#","tx_id":"#);
    json_to!(&mut out, &tx)?;
    out.extend_from_slice(
        format!(r#","version":{REPLAY_VERSION}}},"diff":{{"changed_inputs":"#).as_bytes(),
    );
    write_changes(&mut out, &diff.changed_inputs)?;
    out.extend_from_slice(br#","recomputed_dependents":"#);
    write_changes(&mut out, &diff.recomputed_dependents)?;
    out.extend_from_slice(br#","tx_id":"#);
    json_to!(&mut out, &tx)?;
    out.extend_from_slice(b"}}}");
    Ok(out)
}

/// `[CellChange]` as `serde_json::to_value` orders it: keys sorted.
fn write_changes(out: &mut Vec<u8>, changes: &[CellChange]) -> Result<()> {
    out.push(b'[');
    for (i, change) in changes.iter().enumerate() {
        if i > 0 {
            out.push(b',');
        }
        out.extend_from_slice(br#"{"after":"#);
        json_to!(&mut *out, &change.after)?;
        out.extend_from_slice(br#","before":"#);
        json_to!(&mut *out, &change.before)?;
        out.extend_from_slice(format!(r#","col":{},"formula_hash":"#, change.col).as_bytes());
        json_to!(&mut *out, &change.formula_hash)?;
        out.extend_from_slice(
            format!(r#","row":{},"sheet_id":{}}}"#, change.row, change.sheet_id).as_bytes(),
        );
    }
    out.push(b']');
    Ok(())
}

impl Sessions {
    /// Dispatch a single synchronous request, borrowing the original XLSX
    /// bytes only for open or restore. Successful export returns raw ZIP data.
    pub fn call(&mut self, request: &[u8], xlsx: &[u8]) -> Vec<u8> {
        serde_json::from_slice(request)
            .map_err(|_| INVALID)
            .and_then(|request| self.dispatch(&request, xlsx))
            .unwrap_or_else(|code| super::error(code).into_bytes())
    }

    fn dispatch(&mut self, request: &Value, xlsx: &[u8]) -> Result<Vec<u8>> {
        let op = text(request, "op")?;
        if !xlsx.is_empty() && !matches!(op, "open" | "restore") {
            return Err(INVALID);
        }
        match op {
            "open" | "create" | "restore" => return self.start(op, request, xlsx),
            "inspect" | "resolve" | "read" | "apply" | "export" | "close" | "digest"
            | "checkpoint" | "cells" | "replay" => (),
            _ => return Err(INVALID),
        }
        let handle = text(request, "handle")?;
        if op == "close" {
            self.books.remove(handle).ok_or("StaleHandle")?;
            return Ok(ok(Value::Null));
        }
        let session = self.books.get_mut(handle).ok_or("StaleHandle")?;
        let book = &session.book;
        let payload = match op {
            "inspect" => {
                let names: Vec<_> = book
                    .session_names()
                    .map(|n| {
                        let definition = match n.definition {
                            Definition::Formula(formula) => formula.to_owned(),
                            #[cfg(feature = "xlsx_io")]
                            Definition::Lambda(f) => ironcalc::export::lambda_definition(f),
                            #[cfg(not(feature = "xlsx_io"))]
                            Definition::Lambda(_) => String::from("LAMBDA"),
                        };
                        json!({
                            "name": n.name,
                            "scope": n.scope,
                            "definition": definition,
                            "hidden": n.hidden,
                        })
                    })
                    .collect();
                json!({"sheets":book.sheet_catalog(), "names":names})
            }
            "resolve" => {
                let target = book.resolve_reference(text(request, "ref")?)?;
                let (top, left, bottom, right) = target.bounds();
                json!({"sheet_id":target.sheet_id(), "top":top, "left":left, "bottom":bottom,
                    "right":right, "canonical":target.canonical()})
            }
            "read" => session.read(request)?,
            "digest" => json!(value_digest(book)),
            "checkpoint" => {
                let (clock, seed) = host(request)?;
                json!(book.checkpoint(clock, seed))
            }
            "cells" => json!(book.populated_cells()),
            "replay" => {
                let delta = &request["delta"];
                replay_header(delta, session.book.tx() + 1)?;
                if text(delta, "base_id")? != session.base_id {
                    return Err("BaseMismatch");
                }
                session.apply(delta)?;
                Value::Null
            }
            "apply" => {
                let diff = session.apply(request)?;
                return applied(&diff, &session.base_id, request);
            }
            #[cfg(not(feature = "xlsx_io"))]
            "export" => return Err("ExportFailed"),
            #[cfg(feature = "xlsx_io")]
            "export" => {
                return save_xlsx_to_writer_with_calc(
                    book.model(),
                    &session.calc,
                    Cursor::new(Vec::new()),
                )
                .map(Cursor::into_inner)
                .map_err(|_| "ExportFailed")
            }
            _ => return Err(INVALID),
        };
        Ok(ok(payload))
    }

    fn start(&mut self, op: &str, request: &Value, xlsx: &[u8]) -> Result<Vec<u8>> {
        let (kind, source) = match op {
            "create" => ("empty", request),
            "open" if request["format"].as_str() == Some("csv") => ("csv", request),
            "open" => ("xlsx", request),
            _ => {
                let base = &request["base"];
                replay_header(base, 0)?;
                (text(base, "kind")?, base)
            }
        };
        if kind == "empty" && !xlsx.is_empty() {
            return Err(INVALID);
        }
        let (clock, seed) = host(source)?;
        let digest = Sha256::new()
            .chain_update(format!("m8:{REPLAY_VERSION}:{kind}:{clock}:{seed}:"))
            .chain_update(xlsx)
            .finalize();
        let base_id = format!("{digest:x}");
        if op == "restore" && text(source, "id")? != base_id {
            return Err("BaseMismatch");
        }
        let (book, calc) = match kind {
            "empty" => (
                Workbook::new().map_err(|_| "InvalidEdit")?,
                CalcProperties::default(),
            ),
            #[cfg(not(feature = "xlsx_io"))]
            "xlsx" => return Err("InvalidXlsx"),
            #[cfg(feature = "xlsx_io")]
            "xlsx" => {
                let file = load_from_xlsx_bytes(xlsx, "workbook", "en", "UTC")
                    .map_err(|e| engine_error(&e.to_string(), "InvalidXlsx"))?;
                let calc = load_calc_properties_from_xlsx_bytes(xlsx).map_err(|_| "InvalidXlsx")?;
                let book = Workbook::from_import(file, clock, seed)
                    .map_err(|e| engine_error(&e, "InvalidXlsx"))?;
                (book, calc)
            }
            "csv" => {
                let cells = parse_csv(xlsx)?;
                let book = Workbook::from_inputs(cells, clock, seed)
                    .map_err(|e| engine_error(&e, "InvalidCsv"))?;
                (book, CalcProperties::default())
            }
            _ => return Err(INVALID),
        };
        let mut session = Session {
            book,
            base_id,
            calc,
        };
        if op == "restore" {
            let mut at = 0;
            if let Some(checkpoint) = request.get("checkpoint").filter(|c| !c.is_null()) {
                let checkpoint = checkpoint.as_str().ok_or(INVALID)?;
                at = session
                    .book
                    .resume(checkpoint)
                    .map_err(|_| "BaseMismatch")?
                    .0;
            }
            for (i, delta) in request["deltas"]
                .as_array()
                .ok_or(INVALID)?
                .iter()
                .enumerate()
            {
                replay_header(delta, at + i as u64 + 1)?;
                if text(delta, "base_id")? != session.base_id {
                    return Err("BaseMismatch");
                }
                session.apply(delta)?;
            }
        }
        self.next = self.next.checked_add(1).ok_or(INVALID)?;
        let handle = self.next.to_string();
        let result = ok(json!({"handle":handle, "base":{"version":REPLAY_VERSION,
            "id":session.base_id, "kind":kind, "tx_id":"0", "clock_ms":source["clock_ms"],
            "seed":source["seed"]}}));
        self.books.insert(handle, session);
        Ok(result)
    }
}

impl Session {
    fn apply(&mut self, request: &Value) -> Result<MutationDiff> {
        let (clock, seed) = host(request)?;
        let edits = request["edits"].as_array().ok_or(INVALID)?;
        if edits.len() > 500 {
            return Err("BatchLimitExceeded");
        }
        if edits.iter().any(|edit| {
            edit["input"].as_str().is_some_and(|input| {
                let text = input.strip_prefix('\'').unwrap_or(input);
                text.len() > MAX_CELL_TEXT && text.encode_utf16().count() > MAX_CELL_TEXT
            })
        }) {
            return Err("CellTooLong");
        }
        let delta = json!({"version":REPLAY_VERSION, "base_id":self.base_id,
            "tx_id":u64::MAX.to_string(), "clock_ms":request["clock_ms"], "seed":request["seed"],
            "edits":edits});
        if serde_json::to_string(&delta).map_err(|_| INVALID)?.len() > MAX_DELTA {
            return Err("DeltaTooLarge");
        }
        let ops = edits
            .iter()
            .map(|edit| {
                let target = self.book.resolve_reference(text(edit, "ref")?)?;
                target.edit(text(edit, "input")?)
            })
            .collect::<Result<_>>()?;
        self.book
            .apply_session_batch(ops, clock, seed)
            .map_err(|e| engine_error(&e, "InvalidEdit"))
    }

    fn read(&self, request: &Value) -> Result<Value> {
        let limit = request["limit"].as_u64().ok_or(INVALID)?;
        let formulas = request["formulas"].as_bool().ok_or(INVALID)?;
        let target = self.book.resolve_reference(text(request, "ref")?)?;
        let (rows, cols) = target.read_size(limit)?;
        let sheet = target.sheet();
        let (top, left, ..) = target.bounds();
        let mut values = Vec::new();
        let mut expressions = Vec::new();
        for row in top..top + rows {
            let mut cells = Vec::new();
            let mut inputs = Vec::new();
            for col in left..left + cols {
                cells.push(
                    self.book
                        .cell_value(sheet, row, col)
                        .map_err(|_| "InvalidEdit")?,
                );
                if formulas {
                    inputs.push(
                        self.book
                            .model()
                            .get_cell_formula(sheet, row, col)
                            .map_err(|_| "InvalidEdit")?,
                    );
                }
            }
            values.push(cells);
            if formulas {
                expressions.push(inputs);
            }
        }
        let mut result = json!({"rows":rows, "cols":cols, "values":values});
        if formulas {
            result["formulas"] = json!(expressions);
        }
        Ok(result)
    }
}

/// The SHA-256 value digest of the committed cells: one compact
/// `[sheet_id,row,col,raw_or_null,typed_value]` line per nonblank or
/// authored cell, sorted by address.
fn value_digest(book: &Workbook) -> String {
    let catalog = book.sheet_catalog();
    let mut hash = Sha256::new();
    for (s, r, c) in book.populated_cells() {
        let index = catalog.iter().position(|x| x.0 == s).unwrap_or_default() as u32;
        let value = book
            .cell_value(index, r, c)
            .unwrap_or(engine_core::CellValue::Blank);
        let raw = book
            .cell_input(s, r, c)
            .ok()
            .flatten()
            .filter(|v| !v.is_empty());
        let line = serde_json::to_string(&(s, r, c, raw, value)).unwrap_or_default();
        hash.update(line.as_bytes());
        hash.update(b"\n");
    }
    format!("{:x}", hash.finalize())
}

const MAX_CSV_RECORDS: usize = 1_048_576;
const MAX_CSV_FIELDS: usize = 16_384;

/// RFC 4180 with a comma separator: `(row, column, text)` of every nonempty
/// field, one-based. Records end with CRLF, LF or a lone CR outside quotes.
fn parse_csv(bytes: &[u8]) -> Result<Vec<(i32, i32, String)>> {
    const BAD: &str = "InvalidCsv";
    let text = std::str::from_utf8(bytes).map_err(|_| BAD)?;
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let b = text.as_bytes();
    let mut cells = Vec::new();
    let (mut i, mut record, mut field) = (0usize, 0usize, 0usize);
    if b.is_empty() {
        return Ok(cells);
    }
    loop {
        let value = if b.get(i) == Some(&b'"') {
            let mut out = String::new();
            i += 1;
            loop {
                let start = i;
                while i < b.len() && b[i] != b'"' {
                    i += 1;
                }
                if i >= b.len() {
                    return Err(BAD);
                }
                out.push_str(&text[start..i]);
                if b.get(i + 1) == Some(&b'"') {
                    out.push('"');
                    i += 2;
                } else {
                    i += 1;
                    break;
                }
            }
            if !matches!(b.get(i), None | Some(b',' | b'\n' | b'\r')) {
                return Err(BAD);
            }
            out
        } else {
            let start = i;
            while i < b.len() && !matches!(b[i], b',' | b'\n' | b'\r') {
                if b[i] == b'"' {
                    return Err(BAD);
                }
                i += 1;
            }
            text[start..i].to_owned()
        };
        if field >= MAX_CSV_FIELDS || record >= MAX_CSV_RECORDS {
            return Err(BAD);
        }
        if value.encode_utf16().count() > MAX_CELL_TEXT {
            return Err("CellTooLong");
        }
        if !value.is_empty() {
            cells.push((record as i32 + 1, field as i32 + 1, value));
        }
        match b.get(i) {
            None => break,
            Some(b',') => {
                i += 1;
                field += 1;
            }
            _ => {
                i += if b[i] == b'\r' && b.get(i + 1) == Some(&b'\n') {
                    2
                } else {
                    1
                };
                record += 1;
                field = 0;
                if i >= b.len() {
                    break;
                }
            }
        }
    }
    Ok(cells)
}

#[cfg(test)]
mod csv_tests {
    use super::parse_csv;

    fn cells(text: &str) -> Vec<(i32, i32, String)> {
        parse_csv(text.as_bytes()).unwrap()
    }

    fn cell(row: i32, col: i32, text: &str) -> (i32, i32, String) {
        (row, col, text.to_owned())
    }

    #[test]
    fn record_terminators() {
        let want = vec![
            cell(1, 1, "a"),
            cell(1, 2, "b"),
            cell(2, 1, "c"),
            cell(3, 1, "d"),
        ];
        assert_eq!(cells("a,b\nc\nd"), want);
        assert_eq!(cells("a,b\r\nc\r\nd\r\n"), want);
        assert_eq!(cells("a,b\rc\rd\r"), want);
        assert_eq!(cells("a,\"b\"\rc\r\nd\n"), want);
        assert_eq!(cells("a\r\rb"), vec![cell(1, 1, "a"), cell(3, 1, "b")]);
    }

    #[test]
    fn quoted_fields_keep_separators_and_quotes() {
        assert_eq!(
            cells("\u{feff}\"x,\ry\r\n\"\"z\"\"\",=A1*2\n"),
            vec![cell(1, 1, "x,\ry\r\n\"z\""), cell(1, 2, "=A1*2")]
        );
        assert_eq!(cells(""), vec![]);
        assert_eq!(cells("\u{feff}"), vec![]);
        assert_eq!(cells(",,\n,x"), vec![cell(2, 2, "x")]);
    }

    #[test]
    fn refusals() {
        for bad in ["\"open", "a\"b", "\"a\"b", "\"a\" ,b"] {
            assert_eq!(parse_csv(bad.as_bytes()), Err("InvalidCsv"), "{bad:?}");
        }
        assert_eq!(parse_csv(b"\xff"), Err("InvalidCsv"));
        assert_eq!(parse_csv(",".repeat(16_384).as_bytes()), Err("InvalidCsv"));
        assert!(parse_csv(",".repeat(16_383).as_bytes()).is_ok());
        assert_eq!(parse_csv("x".repeat(32_768).as_bytes()), Err("CellTooLong"));
        assert!(parse_csv("x".repeat(32_767).as_bytes()).is_ok());
    }
}
