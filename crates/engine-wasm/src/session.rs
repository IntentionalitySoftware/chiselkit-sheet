//! Session ABI 1 and its base-plus-journal format. The host owns persistence.

use std::collections::BTreeMap;
use std::io::Cursor;

use engine_core::structure::{CellState, Structural};
use engine_core::{session::Definition, CellChange, MutationDiff, Workbook};
use ironcalc::{
    export::save_xlsx_to_writer_with_calc,
    import::{load_calc_properties_from_xlsx_bytes, load_from_xlsx_bytes, CalcProperties},
};
use ironcalc::base::types::DefinedName;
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
    let version = record["version"].as_u64().ok_or(INVALID)?;
    // Version 2 (M11): a transaction of ordered entries, never a base or an M8 delta.
    let entries = tx > 0 && record["entries"].is_array() && record.get("edits").is_none();
    if version != REPLAY_VERSION as u64 && !(version == 2 && entries) {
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
            | "checkpoint" | "cells" | "replay" | "apply2" | "transition" | "describe"
            | "trace" | "integrity" | "state" => (),
            _ => return Err(INVALID),
        }
        let handle = text(request, "handle")?;
        if op == "close" {
            self.books.remove(handle).ok_or("StaleHandle")?;
            return Ok(ok(Value::Null));
        }
        if op == "transition" {
            let target = text(request, "target")?;
            let from = &self.books.get(handle).ok_or("StaleHandle")?.book;
            let to = &self.books.get(target).ok_or("StaleHandle")?.book;
            let entries = from.transition(to, &[], None).map_err(|_| "InvalidEdit")?;
            return Ok(ok(json!(entries)));
        }
        let session = self.books.get_mut(handle).ok_or("StaleHandle")?;
        let book = &session.book;
        let payload = match op {
            "inspect" => json!({"sheets":book.sheet_catalog(), "names":names_of(book)}),
            "state" => json!({"sheets":book.sheet_catalog(), "names":names_of(book)}),
            "describe" => {
                let budget = request["budget"].as_u64().ok_or(INVALID)? as usize;
                match book.describe_model(budget) {
                    Ok(text) => json!({"catalogue": text}),
                    Err(text) => {
                        let details: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
                        json!({"refused": details["code"].as_str().unwrap_or("BudgetExceeded"), "details": details})
                    }
                }
            }
            "trace" => {
                let target = book.resolve_reference(text(request, "ref")?)?;
                let (top, left, bottom, right) = target.bounds();
                if (top, left) != (bottom, right) {
                    return Err("NotSingleCell");
                }
                let addr = (target.sheet_id(), top, left);
                match book.trace_cell(addr) {
                    Ok(proof) => json!({"proof": serde_json::to_value(&proof).map_err(|_| INVALID)?}),
                    Err(message) => json!({"refused": "TraceInexact", "message": message}),
                }
            }
            "integrity" => {
                let flags = book.verify_integrity().map_err(|_| "InvalidEdit")?;
                json!({"flags": serde_json::to_value(&flags).map_err(|_| INVALID)?})
            }
            "apply2" => {
                let out = session.apply2(request)?;
                return Ok(ok(out));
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
                let inner = book.checkpoint(clock, seed);
                if book.is_m11() {
                    let bytes = save_xlsx_to_writer_with_calc(book.model(), &session.calc, Cursor::new(Vec::new()))
                        .map(Cursor::into_inner)
                        .map_err(|_| "ExportFailed")?;
                    let names: Vec<Value> = book
                        .model()
                        .workbook
                        .defined_names
                        .iter()
                        .map(|n| json!([n.name, n.formula, n.sheet_id, n.hidden, n.comment]))
                        .collect();
                    json!(json!({"m11": hex(&bytes), "names": names, "max_sheet_id": book.max_sheet_id(),
                        "inner": inner}).to_string())
                } else {
                    json!(inner)
                }
            }
            "cells" => json!(book.populated_cells()),
            "replay" => {
                let delta = &request["delta"];
                replay_header(delta, session.book.tx() + 1)?;
                if text(delta, "base_id")? != session.base_id {
                    return Err("BaseMismatch");
                }
                session.replay(delta)?;
                Value::Null
            }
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
                at = resume(&mut session.book, checkpoint).map_err(|_| "BaseMismatch")?;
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
                session.replay(delta)?;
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

/// Resumes a session at a checkpoint: an M10 input checkpoint over the base,
/// or an M11 one whose workbook (tabs, names, formats) travels as .xlsx.
fn resume(book: &mut Workbook, checkpoint: &str) -> std::result::Result<u64, String> {
    let value: Value = serde_json::from_str(checkpoint).map_err(|e| e.to_string())?;
    let Some(bytes) = value.get("m11").and_then(Value::as_str) else {
        return Ok(book.resume(checkpoint)?.0);
    };
    let mut file = load_from_xlsx_bytes(&unhex(bytes)?, "workbook", "en", "UTC").map_err(|e| e.to_string())?;
    // Names travel as written: .xlsx keeps only what Excel's syntax can hold.
    let names = value["names"].as_array().ok_or("names")?;
    file.defined_names = names
        .iter()
        .map(|n| {
            Some(DefinedName {
                name: n[0].as_str()?.to_string(),
                formula: n[1].as_str()?.to_string(),
                sheet_id: if n[2].is_null() { None } else { Some(n[2].as_u64()? as u32) },
                hidden: n[3].as_bool()?,
                comment: n[4].as_str()?.to_string(),
            })
        })
        .collect::<Option<_>>()
        .ok_or("names")?;
    let model = engine_core::import_model(file)?;
    let max_sheet_id = value["max_sheet_id"].as_u64().ok_or("max_sheet_id")? as u32;
    let inner = value["inner"].as_str().ok_or("inner")?;
    Ok(book.resume_model(model, max_sheet_id, inner)?.0)
}

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(DIGITS[(b >> 4) as usize] as char);
        out.push(DIGITS[(b & 15) as usize] as char);
    }
    out
}

fn unhex(text: &str) -> std::result::Result<Vec<u8>, String> {
    let digit = |c: u8| match c {
        b'0'..=b'9' => Ok(c - b'0'),
        b'a'..=b'f' => Ok(c - b'a' + 10),
        _ => Err("bad hex".to_string()),
    };
    if text.len() % 2 != 0 {
        return Err("odd hex".into());
    }
    text.as_bytes().chunks(2).map(|p| Ok(digit(p[0])? << 4 | digit(p[1])?)).collect()
}

fn names_of(book: &Workbook) -> Value {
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
    json!(names)
}

const PUBLIC: &[&str] = &[
    "MissingSheet", "MissingName", "FormatAreaExceeded", "InvalidReference", "AmbiguousName",
    "NonRangeName", "NotSingleCell", "InvalidRequest", "FormulaNestingExceeded", "CellTooLong",
    "BatchLimitExceeded", "DeltaTooLarge", "InvalidEdit",
];

fn refusal(message: &str) -> Value {
    if let Some(reason) = message.strip_prefix("InvalidStructure:") {
        return json!({"refused": "InvalidStructure", "reason": reason});
    }
    if message.starts_with("FormulaNestingExceeded") {
        return json!({"refused": "FormulaNestingExceeded"});
    }
    if PUBLIC.contains(&message) {
        return json!({"refused": message});
    }
    json!({"refused": "InvalidEdit", "message": message})
}

fn shift_key(st: &Structural, (s, r, c): (u32, i32, i32)) -> Option<(u32, i32, i32)> {
    if s != st.sheet_id {
        return Some((s, r, c));
    }
    let line = |v: i32, insert: bool| -> Option<i32> {
        if insert {
            Some(if v >= st.at { v + st.count } else { v })
        } else if v >= st.at && v < st.at + st.count {
            None
        } else if v >= st.at + st.count {
            Some(v - st.count)
        } else {
            Some(v)
        }
    };
    match st.op {
        "insertRows" => line(r, true).map(|r| (s, r, c)),
        "deleteRows" => line(r, false).map(|r| (s, r, c)),
        "insertColumns" => line(c, true).map(|c| (s, r, c)),
        "deleteColumns" => line(c, false).map(|c| (s, r, c)),
        "deleteSheet" => None,
        _ => Some((s, r, c)),
    }
}

const MAX_CHANGE_CELLS: usize = 10_000;

impl Session {
    fn replay(&mut self, delta: &Value) -> Result<()> {
        if delta["version"].as_u64() == Some(2) {
            let (clock, seed) = host(delta)?;
            let entries = delta["entries"].as_array().ok_or(INVALID)?;
            let (book, ..) = self
                .book
                .stage_entries(entries, clock, seed, true)
                .map_err(|_| "ReplayFailed")?;
            self.book = book;
            Ok(())
        } else {
            self.apply(delta).map(|_| ())
        }
    }

    fn apply2(&mut self, request: &Value) -> Result<Value> {
        let (clock, seed) = host(request)?;
        let entries = request["entries"].as_array().ok_or(INVALID)?;
        let unbounded = request["unbounded"].as_bool() == Some(true);
        if !unbounded && entries.len() > 500 {
            return Ok(json!({"refused": "BatchLimitExceeded"}));
        }
        if entries.iter().any(|edit| {
            edit.get("op").is_none()
                && edit["input"].as_str().is_some_and(|input| {
                    let text = input.strip_prefix('\'').unwrap_or(input);
                    text.len() > MAX_CELL_TEXT && text.encode_utf16().count() > MAX_CELL_TEXT
                })
        }) {
            return Ok(json!({"refused": "CellTooLong"}));
        }
        let cell_only = !unbounded && entries.iter().all(|e| e.get("op").is_none());
        let tx = (self.book.tx() + 1).to_string();
        let delta = if cell_only {
            json!({"base_id": self.base_id, "clock_ms": request["clock_ms"], "edits": entries,
                "seed": request["seed"], "tx_id": tx, "version": REPLAY_VERSION})
        } else {
            json!({"base_id": self.base_id, "clock_ms": request["clock_ms"], "entries": entries,
                "seed": request["seed"], "tx_id": tx, "version": 2})
        };
        if serde_json::to_string(&delta).map_err(|_| INVALID)?.len() > MAX_DELTA {
            return Ok(json!({"refused": "DeltaTooLarge"}));
        }
        let old = &self.book;
        let (new, diff, structurals, touched) = if cell_only {
            let mut ops = Vec::new();
            let mut touched = std::collections::BTreeSet::new();
            for edit in entries {
                let target = match old.resolve_reference(text(edit, "ref")?) {
                    Ok(t) => t,
                    Err(code) => return Ok(refusal(code)),
                };
                let (top, left, ..) = target.bounds();
                touched.insert((target.sheet_id(), top, left));
                match target.edit(text(edit, "input")?) {
                    Ok(op) => ops.push(op),
                    Err(code) => return Ok(refusal(code)),
                }
            }
            let mut staged = old.clone_book().map_err(|_| "InvalidEdit")?;
            match staged.apply_batch(ops, clock, seed) {
                Ok((diff, _)) => (staged, diff, Vec::new(), touched),
                Err(e) => return Ok(refusal(&e)),
            }
        } else {
            match old.stage_entries(entries, clock, seed, true) {
                Ok(r) => r,
                Err(e) => return Ok(refusal(&e)),
            }
        };
        // change data
        let (mut before, after) = if structurals.is_empty() && cell_only {
            let mut keys = touched.clone();
            for c in diff.changed_inputs.iter().chain(&diff.recomputed_dependents) {
                keys.insert((c.sheet_id, c.row, c.col));
            }
            keys.extend(old.anchors());
            keys.extend(new.anchors());
            (old.grid_of(&keys), new.grid_of(&keys))
        } else {
            (old.grid(), new.grid())
        };
        for st in &structurals {
            before = before
                .into_iter()
                .filter_map(|(k, v)| shift_key(st, k).map(|k| (k, v)))
                .collect();
        }
        let empty = CellState::empty();
        let keys: std::collections::BTreeSet<_> = before.keys().chain(after.keys()).copied().collect();
        let mut cells = Vec::new();
        for key in keys {
            let b = before.get(&key).unwrap_or(&empty);
            let a = after.get(&key).unwrap_or(&empty);
            if a != b {
                cells.push(a.to_json(key));
            }
        }
        let mut changes = json!({"tx": tx, "structure": structurals.iter().map(Structural::to_json).collect::<Vec<_>>()});
        let sheets_changed = old.sheet_catalog() != new.sheet_catalog();
        if sheets_changed {
            changes["sheets"] = json!(new.sheet_catalog());
        }
        let (old_names, new_names) = (names_of(old), names_of(&new));
        let names_changed = old_names != new_names;
        if names_changed {
            changes["names"] = new_names;
        }
        if cells.len() > MAX_CHANGE_CELLS {
            changes["cells"] = Value::Null;
            changes["truncated"] = json!(true);
        } else {
            changes["cells"] = json!(cells);
        }
        // undo
        let previous = if cell_only {
            new.transition_cells(old, &touched, Some(500))
        } else {
            new.transition(old, &structurals, Some(500))
        };
        let previous = match previous {
            Ok(p) => p,
            Err(_) => None,
        };
        let structural = !structurals.is_empty() || sheets_changed || names_changed;
        let diff_json = json!({"changed_inputs": diff.changed_inputs, "recomputed_dependents": diff.recomputed_dependents,
            "tx_id": diff.tx_id.to_string()});
        self.book = new;
        Ok(json!({"diff": diff_json, "delta": delta, "changes": changes, "previous": previous,
            "touched": touched.into_iter().collect::<Vec<_>>(), "structural": structural}))
    }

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
        let display = request["display"].as_bool() == Some(true);
        let formats = request["formats"].as_bool() == Some(true);
        let spills = request["spills"].as_bool() == Some(true);
        let (mut displays, mut fmts, mut sps) = (Vec::new(), Vec::new(), Vec::new());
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
            if display || formats || spills {
                let (mut d, mut f, mut p) = (Vec::new(), Vec::new(), Vec::new());
                for col in left..left + cols {
                    let state = self.book.cell_state(sheet, row, col);
                    d.push(json!(state.display));
                    f.push(json!(state.format));
                    p.push(state.spill.map(|(r, c)| json!({"rows": r, "cols": c})).unwrap_or(Value::Null));
                }
                displays.push(d);
                fmts.push(f);
                sps.push(p);
            }
        }
        let mut result = json!({"rows":rows, "cols":cols, "values":values});
        if formulas {
            result["formulas"] = json!(expressions);
        }
        if display {
            result["display"] = json!(displays);
        }
        if formats {
            result["formats"] = json!(fmts);
        }
        if spills {
            result["spills"] = json!(sps);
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

#[cfg(test)]
mod checkpoint_tests {
    use super::Sessions;
    use serde_json::{json, Value};

    fn call(s: &mut Sessions, request: Value) -> Value {
        serde_json::from_slice(&s.call(request.to_string().as_bytes(), &[])).unwrap()
    }

    fn state(s: &mut Sessions, handle: &str) -> Value {
        let inspect = call(s, json!({"op": "inspect", "handle": handle}));
        let reads: Vec<Value> = inspect["ok"]["sheets"]
            .as_array()
            .unwrap()
            .iter()
            .map(|tab| {
                let r = format!("'{}'!A1:F12", tab[1].as_str().unwrap());
                call(s, json!({"op": "read", "handle": handle, "ref": r, "limit": 100,
                    "formulas": true, "display": true, "formats": true, "spills": true}))
            })
            .collect();
        json!([inspect, reads, call(s, json!({"op": "digest", "handle": handle}))])
    }

    /// An M11 checkpoint (the workbook as .xlsx, names as data) restores the
    /// same tabs, IDs, names, formulas, formats, spills and digest as the live
    /// session and as a full replay of its deltas.
    #[test]
    fn m11_checkpoint_restores_structure() {
        let mut s = Sessions::default();
        let started = call(&mut s, json!({"op": "create", "clock_ms": "1704067200000", "seed": "7"}));
        let handle = started["ok"]["handle"].as_str().unwrap().to_string();
        let base = started["ok"]["base"].clone();
        let batches = [
            json!([{"ref": "A1", "input": "5"}, {"ref": "B1", "input": "=SEQUENCE(3)"}, {"ref": "C1", "input": "8%"}]),
            json!([{"op": "addSheet", "name": "Data"}, {"ref": "Data!A5", "input": "3"},
                {"ref": "A3", "input": "=Data!A5+1"}, {"op": "defineName", "name": "Rate", "scope": null, "definition": "=Data!$A$5"},
                {"op": "defineName", "name": "Gone", "scope": null, "definition": "=Data!$A$9"}]),
            json!([{"op": "insertRows", "ref": "1:2"}, {"op": "setFormat", "ref": "A3:A5", "format": "0.00"},
                {"op": "deleteRows", "ref": "Data!9:9"}, {"op": "addSheet", "name": "Tmp", "id": 40}]),
            json!([{"op": "addSheet", "name": "Other", "index": 0}, {"ref": "Other!A1", "input": "=Data!A5"},
                {"op": "deleteSheet", "sheet": "Data"}, {"op": "moveSheet", "sheet": "Other", "index": 1}]),
        ];
        let mut deltas = Vec::new();
        for (i, entries) in batches.iter().enumerate() {
            let r = call(&mut s, json!({"op": "apply2", "handle": handle, "clock_ms": "1704067200000",
                "seed": (i + 11).to_string(), "entries": entries, "unbounded": false}));
            assert!(r["ok"]["refused"].is_null(), "{r}");
            deltas.push(r["ok"]["delta"].clone());
        }
        let live = state(&mut s, &handle);
        let checkpoint = call(&mut s, json!({"op": "checkpoint", "handle": handle, "clock_ms": "1704067200000", "seed": "14"}));
        let checkpoint = checkpoint["ok"].as_str().unwrap().to_string();
        assert!(checkpoint.contains("\"m11\""));
        let restored = call(&mut s, json!({"op": "restore", "base": base, "deltas": [], "checkpoint": checkpoint}));
        let restored = restored["ok"]["handle"].as_str().unwrap().to_string();
        assert_eq!(state(&mut s, &restored), live);
        let replayed = call(&mut s, json!({"op": "restore", "base": base, "deltas": deltas}));
        let replayed = replayed["ok"]["handle"].as_str().unwrap().to_string();
        assert_eq!(state(&mut s, &replayed), live);
    }
}
