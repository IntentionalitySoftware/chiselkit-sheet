//! Session ABI 1 and its base-plus-journal format. The host owns persistence.

use std::collections::BTreeMap;
use std::io::Cursor;

use engine_core::{session::Definition, CellChange, MutationDiff, Workbook};
use ironcalc::{
    export::save_xlsx_to_writer_with_calc,
    import::{load_calc_properties_from_xlsx_bytes, load_from_xlsx_bytes, CalcProperties},
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

#[cfg(test)]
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
            "inspect" | "resolve" | "read" | "apply" | "export" | "close" => (),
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
                            Definition::Lambda(f) => ironcalc::export::lambda_definition(f),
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
            "apply" => {
                let diff = session.apply(request)?;
                return applied(&diff, &session.base_id, request);
            }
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
            "open" => ("xlsx", request),
            _ => {
                let base = &request["base"];
                replay_header(base, 0)?;
                (text(base, "kind")?, base)
            }
        };
        if kind != "xlsx" && !xlsx.is_empty() {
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
            "xlsx" => {
                let file = load_from_xlsx_bytes(xlsx, "workbook", "en", "UTC")
                    .map_err(|e| engine_error(&e.to_string(), "InvalidXlsx"))?;
                let calc = load_calc_properties_from_xlsx_bytes(xlsx).map_err(|_| "InvalidXlsx")?;
                let book = Workbook::from_import(file, clock, seed)
                    .map_err(|e| engine_error(&e, "InvalidXlsx"))?;
                (book, calc)
            }
            _ => return Err(INVALID),
        };
        let mut session = Session {
            book,
            base_id,
            calc,
        };
        if op == "restore" {
            for (i, delta) in request["deltas"]
                .as_array()
                .ok_or(INVALID)?
                .iter()
                .enumerate()
            {
                replay_header(delta, i as u64 + 1)?;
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
