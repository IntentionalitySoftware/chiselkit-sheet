//! Session ABI 1 and its base-plus-journal format. The host owns persistence.

use std::cell::OnceCell;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::io::Cursor;
use std::ops::{Deref, DerefMut};

use engine_core::structure::{canonical, format_name, valid_time_zone, CellState, Structural};
use engine_core::{session::Definition, CellChange, Edit, Incremental, MutationDiff, Workbook};
use ironcalc::{
    export::save_xlsx_to_writer_with_calc,
    import::{expanded_within, load_calc_properties_from_xlsx_bytes, load_from_xlsx_bytes, CalcProperties},
};
use ironcalc::base::types::DefinedName;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

#[cfg(test)]
mod binding_property;
mod digest;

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
    book: Book,
    base_id: String,
    /// The calculation settings of the opened file, written back on export.
    calc: CalcProperties,
    /// Lazily replayed rows wait for one evaluation as the last of them ran.
    pending: Option<(i64, u64)>,
    /// M13 §5 W1: what the last committed write cost (null before one).
    #[cfg(feature = "work_counters")]
    work: Value,
}

type Key = (u32, i32, i32);

/// The session's workbook, and what the last write learned about it that the
/// next one needs: the limit counts and the spill shapes of its anchors. Any
/// mutable access to the workbook forgets both; only `write_cells` and the
/// structural write, which know what changed, keep them across a commit.
struct Book {
    workbook: Workbook,
    kept: Kept,
}

#[derive(Default)]
struct Kept {
    /// `Workbook::limit_counts`, and whether no row or column carries a
    /// number format (`Workbook::plain_row_column_formats`).
    counts: OnceCell<((usize, usize, usize), bool)>,
    /// Every cell whose `CellState::spill` is not null, with it.
    spills: Option<BTreeMap<Key, (i32, i32)>>,
    /// The version 2 digest's block hashes.
    blocks: Option<digest::Blocks>,
    /// The dependency index of the incremental path (DAV-25), kept while
    /// writes ask for it.
    index: Option<Incremental>,
}

impl Book {
    fn new(workbook: Workbook) -> Self {
        Book { workbook, kept: Kept::default() }
    }

    /// `(populated cells, formula cells, tabs)` (M12 §7), counted once.
    fn limit_counts(&self) -> (usize, usize, usize) {
        self.kept_counts().0
    }

    fn kept_counts(&self) -> ((usize, usize, usize), bool) {
        *self
            .kept
            .counts
            .get_or_init(|| (self.workbook.limit_counts(), self.workbook.plain_row_column_formats()))
    }

    /// Takes what is kept, leaving nothing.
    fn take_kept(&mut self) -> Kept {
        std::mem::take(&mut self.kept)
    }
}

impl Deref for Book {
    type Target = Workbook;
    fn deref(&self) -> &Workbook {
        &self.workbook
    }
}

impl DerefMut for Book {
    fn deref_mut(&mut self) -> &mut Workbook {
        self.kept = Kept::default();
        &mut self.workbook
    }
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
    // Version 2 (M11) is a transaction of ordered entries and version 3 (M12)
    // an importCsv: never a base or an M8 delta.
    let has = |key| record.get(key).is_some();
    let fits = match version {
        1 => true,
        2 => tx > 0 && record["entries"].is_array() && !has("edits"),
        3 => tx > 0 && record["csv"].is_object() && !has("edits") && !has("entries"),
        _ => false,
    };
    if !fits {
        return Err("ReplayVersion");
    }
    if text(record, "tx_id")? != tx.to_string() {
        return Err("ReplaySequence");
    }
    Ok(())
}

/// M13 §5 R1: `apply2` and `import` take `recalc`, `"full"` or `"incremental"`
/// (absent: the engine's default, the full pass). `"incremental"` lets a cell
/// write take the incremental path, which falls back to the full pass where
/// it must; the field never reaches the delta or the reply.
fn recalc_mode(request: &Value) -> Result<()> {
    match &request["recalc"] {
        Value::Null => Ok(()),
        Value::String(mode) if mode == "full" || mode == "incremental" => Ok(()),
        _ => Err(INVALID),
    }
}

/// Every stored cell of the workbook, the cells one whole-book walk visits.
#[cfg(feature = "work_counters")]
fn stored_cells(book: &Workbook) -> usize {
    book.model().workbook.worksheets.iter().map(|ws| ws.sheet_data.cells().count()).sum()
}

/// M13 §5 W1: the work of a committed write. A full pass evaluates every
/// formula cell, a partial pass its roots; `cellsRead` counts the cells read to
/// build the diff and the ChangeSet; `cellsHashed` the cells of the digest's
/// blocks that the write rehashed; `indexEntries` is the size of the
/// dependency index after the write.
#[cfg(feature = "work_counters")]
fn work_record(request: &Value, book: &Book, cells_read: usize, cells_hashed: usize, work: Option<engine_core::Work>) -> Value {
    let work = work.unwrap_or(engine_core::Work { full: true, ..Default::default() });
    let fallback = match (request["recalc"].as_str(), work.fallback) {
        (Some("incremental"), _) if work.incremental => Value::Null,
        (Some("incremental"), Some(reason)) => json!(reason),
        (Some("incremental"), None) => json!("structural"),
        _ => json!("not-requested"),
    };
    let evaluated = work.partial + if work.full { book.limit_counts().1 } else { 0 };
    json!({"modes": ["full", "incremental"], "path": if work.incremental { "incremental" } else { "full" },
        "fallback": fallback, "evaluated": evaluated, "cellsRead": cells_read,
        "cellsHashed": cells_hashed, "indexEntries": work.index_entries})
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
        if !xlsx.is_empty() && !matches!(op, "open" | "restore" | "fork" | "replay" | "import") {
            return Err(INVALID);
        }
        match op {
            "open" | "create" | "restore" | "fork" => return self.start(op, request, xlsx),
            "inspect" | "resolve" | "read" | "apply" | "export" | "close" | "digest"
            | "checkpoint" | "cells" | "replay" | "apply2" | "transition" | "describe"
            | "trace" | "integrity" | "state" | "import" | "facts" => (),
            #[cfg(feature = "work_counters")]
            "work" => (),
            _ => return Err(INVALID),
        }
        let handle = text(request, "handle")?;
        if op == "close" {
            self.books.remove(handle).ok_or("StaleHandle")?;
            return Ok(ok(Value::Null));
        }
        #[cfg(feature = "work_counters")]
        if op == "work" {
            return Ok(ok(self.books.get(handle).ok_or("StaleHandle")?.work.clone()));
        }
        if op != "replay" {
            for h in [Some(handle), request["target"].as_str()].into_iter().flatten() {
                if let Some(session) = self.books.get_mut(h) {
                    session.settle();
                }
            }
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
            "facts" => {
                let (cells, formulas, sheets) = book.limit_counts();
                json!({"cells": cells, "formulaCells": formulas, "sheets": sheets, "timeZone": book.time_zone()})
            }
            "apply2" | "import" => {
                recalc_mode(request)?;
                let out = if op == "import" {
                    session.import(request, xlsx)?
                } else {
                    session.apply2(request)?
                };
                if out.get("poisoned").is_some() {
                    self.books.remove(handle);
                }
                return Ok(ok(out));
            }
            "resolve" => {
                let target = book.resolve_reference(text(request, "ref")?)?;
                let (top, left, bottom, right) = target.bounds();
                json!({"sheet_id":target.sheet_id(), "top":top, "left":left, "bottom":bottom,
                    "right":right, "canonical":target.canonical()})
            }
            "read" => session.read(request)?,
            "digest" => return Ok(ok(json!(session.digest(request)?))),
            "checkpoint" => {
                // M12: every checkpoint carries the workbook (and its values) as
                // .xlsx when it exports; one that cannot keeps M10's form.
                let (clock, seed) = host(request)?;
                let inner = book.checkpoint(clock, seed);
                match save_xlsx_to_writer_with_calc(book.model(), &session.calc, Cursor::new(Vec::new())) {
                    Ok(file) => {
                        let names: Vec<Value> = book
                            .model()
                            .workbook
                            .defined_names
                            .iter()
                            .map(|n| json!([n.name, n.formula, n.sheet_id, n.hidden, n.comment]))
                            .collect();
                        let mut full = json!({"m11": hex(&file.into_inner()), "names": names,
                            "max_sheet_id": book.max_sheet_id(), "inner": inner});
                        if book.time_zone() != "UTC" {
                            full["tz"] = json!(book.time_zone());
                        }
                        json!(full.to_string())
                    }
                    Err(_) if !book.is_m11() => json!(inner),
                    Err(_) => return Err("ExportFailed"),
                }
            }
            "cells" => json!(book.populated_cells()),
            "replay" => {
                let delta = &request["delta"];
                replay_header(delta, session.book.tx() + 1)?;
                if text(delta, "base_id")? != session.base_id {
                    return Err("BaseMismatch");
                }
                session.replay(delta, xlsx, request["lazy"] == json!(true))?;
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
            "fork" => ("fork", request),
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
        // M12 §9: a load's zone other than UTC is part of its base.
        let tz = match &source["tz"] {
            Value::Null => "UTC",
            Value::String(tz) if valid_time_zone(tz) => tz.as_str(),
            _ => return Err("InvalidTimeZone"),
        };
        let zone = if tz == "UTC" { String::new() } else { format!("tz={tz}:") };
        let digest = Sha256::new()
            .chain_update(format!("m8:{REPLAY_VERSION}:{kind}:{clock}:{seed}:{zone}"))
            .chain_update(xlsx)
            .finalize();
        let base_id = format!("{digest:x}");
        if op == "restore" && text(source, "id")? != base_id {
            return Err("BaseMismatch");
        }
        if let Some(max) = request["maxExpanded"].as_u64() {
            if !expanded_within(xlsx, max).map_err(|_| "InvalidXlsx")? {
                return Err("ImportTooLarge");
            }
        }
        // A checkpoint that carries the workbook replaces the base entirely.
        let checkpoint = match request.get("checkpoint").filter(|c| !c.is_null()) {
            Some(c) => Some(c.as_str().ok_or(INVALID)?),
            None => None,
        };
        let full = checkpoint.is_some_and(|c| c.starts_with("{\"inner\""));
        let (mut book, calc) = match kind {
            _ if full => (
                Workbook::new().map_err(|_| "InvalidEdit")?,
                if kind == "xlsx" {
                    load_calc_properties_from_xlsx_bytes(xlsx).map_err(|_| "InvalidXlsx")?
                } else {
                    CalcProperties::default()
                },
            ),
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
            "fork" => {
                let image = std::str::from_utf8(xlsx).map_err(|_| INVALID)?;
                let mut book = Workbook::new().map_err(|_| "InvalidEdit")?;
                if !image.starts_with("{\"inner\"") {
                    return Err(INVALID);
                }
                resume(&mut book, image, false).map_err(|_| INVALID)?;
                (book.into_fork(clock, seed), CalcProperties::default())
            }
            _ => return Err(INVALID),
        };
        if tz != "UTC" && !full {
            book.set_time_zone(tz, clock, seed).map_err(|_| "InvalidTimeZone")?;
        }
        let mut session = Session {
            book: Book::new(book),
            base_id,
            calc,
            pending: None,
            #[cfg(feature = "work_counters")]
            work: Value::Null,
        };
        let mut base = json!({"version":REPLAY_VERSION, "id":session.base_id, "kind":kind,
            "tx_id":"0", "clock_ms":source["clock_ms"], "seed":source["seed"]});
        if op == "restore" {
            let mut at = 0;
            if let Some(checkpoint) = checkpoint {
                let lazy = request["lazy"] == json!(true);
                at = resume(&mut session.book, checkpoint, !lazy).map_err(|_| "BaseMismatch")?;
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
                session.replay(delta, &[], false)?;
            }
        } else if tz != "UTC" {
            base["tz"] = json!(tz);
        }
        self.next = self.next.checked_add(1).ok_or(INVALID)?;
        let handle = self.next.to_string();
        let result = ok(json!({"handle": handle, "base": base}));
        self.books.insert(handle, session);
        Ok(result)
    }
}

/// Resumes a session at a checkpoint: an M10 input checkpoint over the base,
/// or an M11 one whose workbook (tabs, names, formats) travels as .xlsx.
fn resume(book: &mut Workbook, checkpoint: &str, evaluate: bool) -> std::result::Result<u64, String> {
    let value: Value = serde_json::from_str(checkpoint).map_err(|e| e.to_string())?;
    let Some(bytes) = value.get("m11").and_then(Value::as_str) else {
        return Ok(book.resume(checkpoint)?.0);
    };
    let tz = value["tz"].as_str().unwrap_or("UTC");
    let mut file = load_from_xlsx_bytes(&unhex(bytes)?, "workbook", "en", tz).map_err(|e| e.to_string())?;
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
    Ok(book.resume_model(model, max_sheet_id, inner, evaluate)?.0)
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

/// A writer that only counts bytes.
struct Counter(usize);

impl std::io::Write for Counter {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.0 += buf.len();
        Ok(buf.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// A 64-bit fingerprint of a cell state: change data without old grids.
fn fingerprint(state: &CellState) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    state.value.to_string().hash(&mut h);
    (&state.formula, &state.format, &state.display, state.spill).hash(&mut h);
    h.finish()
}

/// The cell edits of an importCsv (M12 §6.1) at `reference`, and the cells
/// they write, or the refusal.
fn csv_ops(book: &Workbook, reference: &str, csv: &[u8]) -> std::result::Result<(Vec<Edit>, BTreeSet<Key>), Value> {
    let anchor = book.resolve_reference(reference).map_err(refusal)?;
    let (top, left, bottom, right) = anchor.bounds();
    if (top, left) != (bottom, right) {
        return Err(refusal("NotSingleCell"));
    }
    let sheet_id = anchor.sheet_id();
    let fields = csv_fields(csv, true).map_err(|code| json!({"refused": code}))?;
    let mut ops = Vec::with_capacity(fields.len());
    let mut touched = BTreeSet::new();
    for (r, c, input) in fields {
        let (row, col) = (top as usize + r, left as usize + c);
        if row > 1_048_576 || col > 16_384 {
            return Err(json!({"refused": "InvalidCsv", "reason": "offSheet"}));
        }
        let (row, col) = (row as i32, col as i32);
        touched.insert((sheet_id, row, col));
        ops.push(Edit::Set { sheet_id, row, col, input });
    }
    Ok((ops, touched))
}

impl Session {
    /// Evaluates lazily replayed rows once.
    fn settle(&mut self) {
        if let Some((clock, seed)) = self.pending.take() {
            self.book.settle(clock, seed);
        }
    }

    /// The value digest in `version` 1 or 2 (absent: 2), the blocks of
    /// version 2 kept for the next write.
    fn digest(&mut self, request: &Value) -> Result<String> {
        match &request["version"] {
            Value::Null => (),
            version if version.as_u64() == Some(2) => (),
            version if version.as_u64() == Some(1) => return Ok(digest::v1(&self.book)),
            _ => return Err(INVALID),
        }
        let blocks = match self.book.kept.blocks.take() {
            Some(blocks) => blocks,
            None => digest::blocks(&self.book).0,
        };
        let out = digest::v2(&blocks);
        self.book.kept.blocks = Some(blocks);
        Ok(out)
    }

    /// One committed row; `lazy` skips evaluation until the next other call.
    fn replay(&mut self, delta: &Value, csv: &[u8], lazy: bool) -> Result<()> {
        let (clock, seed) = host(delta)?;
        let ops = match delta["version"].as_u64() {
            Some(2) => {
                let entries = delta["entries"].as_array().ok_or(INVALID)?;
                let (book, ..) = self
                    .book
                    .stage_entries(entries, clock, seed, !lazy)
                    .map_err(|_| "ReplayFailed")?;
                self.book = Book::new(book);
                None
            }
            Some(3) => {
                let reference = delta["csv"]["ref"].as_str().ok_or(INVALID)?;
                Some(csv_ops(&self.book, reference, csv).map_err(|_| "ReplayFailed")?.0)
            }
            _ if !lazy => {
                self.apply(delta)?;
                None
            }
            _ => Some(
                delta["edits"]
                    .as_array()
                    .ok_or(INVALID)?
                    .iter()
                    .map(|edit| self.book.resolve_reference(text(edit, "ref")?)?.edit(text(edit, "input")?))
                    .collect::<Result<_>>()?,
            ),
        };
        if let Some(ops) = ops {
            let done = if lazy {
                self.book.replay_lazily(ops, clock, seed)
            } else {
                self.book.apply_batch(ops, clock, seed).map(|_| ())
            };
            done.map_err(|_| "ReplayFailed")?;
        }
        if lazy {
            self.pending = Some((clock, seed));
        }
        Ok(())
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
        if cell_only {
            let mut ops = Vec::new();
            let mut touched = BTreeSet::new();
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
            return self.write_cells(request, ops, touched, delta);
        }
        #[cfg(feature = "work_counters")]
        let stored_before = stored_cells(old);
        let (new, diff, structurals, touched) = match old.stage_entries(entries, clock, seed, true) {
            Ok(r) => r,
            Err(e) => return Ok(refusal(&e)),
        };
        // change data
        let mut before = old.grid();
        let after = new.grid();
        for st in &structurals {
            before = before
                .into_iter()
                .filter_map(|(k, v)| shift_key(st, k).map(|k| (k, v)))
                .collect();
        }
        let empty = CellState::empty();
        let keys: BTreeSet<_> = before.keys().chain(after.keys()).copied().collect();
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
        let zone_changed = old.time_zone() != new.time_zone();
        if zone_changed {
            changes["timeZone"] = json!(new.time_zone());
        }
        let count = cells.len();
        if count > MAX_CHANGE_CELLS {
            changes["cells"] = Value::Null;
            changes["truncated"] = json!(true);
        } else {
            changes["cells"] = json!(cells);
        }
        let previous = new.transition(old, &structurals, Some(500)).ok().flatten();
        let structural = !structurals.is_empty() || sheets_changed || names_changed || zone_changed;
        let spills = after.iter().filter_map(|(k, state)| state.spill.map(|s| (*k, s))).collect();
        self.book = Book::new(new);
        self.book.kept.spills = Some(spills);
        // a structural write can move every block: all are hashed again
        let (blocks, _hashed) = digest::blocks(&self.book);
        self.book.kept.blocks = Some(blocks);
        #[cfg(feature = "work_counters")]
        {
            // the engine's value maps and the session's grids, each of the whole book before and after
            let stored = stored_before + stored_cells(&self.book);
            self.work = work_record(request, &self.book, 2 * stored, _hashed, None);
        }
        self.written(request, diff, delta, changes, count, json!(previous), &touched, structural)
    }

    /// importCsv (M12 §6.1): the fields of `csv` as M2 user input from the anchor.
    fn import(&mut self, request: &Value, csv: &[u8]) -> Result<Value> {
        let (ops, touched) = match csv_ops(&self.book, text(request, "ref")?, csv) {
            Ok(r) => r,
            Err(refused) => return Ok(refused),
        };
        let delta = json!({"base_id": self.base_id, "clock_ms": request["clock_ms"], "csv": {"ref": request["ref"]},
            "seed": request["seed"], "tx_id": (self.book.tx() + 1).to_string(), "version": 3});
        self.write_cells(request, ops, touched, delta)
    }

    /// A cell-only write applied in place (M12 §6.3): old states are kept as
    /// fingerprints and the undo from the written cells. A failure once the
    /// batch has started poisons the session: the host drops it.
    fn write_cells(&mut self, request: &Value, ops: Vec<Edit>, touched: BTreeSet<Key>, delta: Value) -> Result<Value> {
        let (clock, seed) = host(request)?;
        if let Err(e) = self.book.check_ops(&ops, seed) {
            return Ok(refusal(&e));
        }
        let mut kept = self.book.take_kept();
        let blocks = kept.blocks.take();
        let incremental = request["recalc"] == json!("incremental");
        let mut index = if incremental { kept.index.take() } else { None };
        let book = &self.book;
        #[cfg(feature = "work_counters")]
        let stored_before = stored_cells(book);
        let mut inputs: BTreeMap<Key, &str> = BTreeMap::new();
        for op in &ops {
            if let Edit::Set { sheet_id, row, col, input } = op {
                inputs.insert((*sheet_id, *row, *col), input);
            }
        }
        // Outside the written cells only a value or a spill shape can change a
        // cell's state: values move in the diff, and the spill shapes kept from
        // the last write are compared with the anchors' after it. Without them,
        // every anchor is fingerprinted before and read after.
        let anchors = match kept.spills {
            Some(_) => BTreeSet::new(),
            None => book.anchors(),
        };
        let old: HashMap<Key, u64> = touched.iter().chain(&anchors).map(|k| (*k, fingerprint(&book.state_at(*k)))).collect();
        let counts_before = kept.counts.get().copied().filter(|(_, plain)| *plain).and_then(|(counts, _)| {
            let cells: Option<Vec<(bool, bool)>> = touched.iter().map(|k| book.limit_count_at(*k)).collect();
            cells.map(|cells| (counts, cells))
        });
        // undo: the written cells whose input changes (at most 500), then their formats
        let mut undo = Some(Vec::new());
        for (key, input) in &inputs {
            let was = book.effective_input(*key);
            if was.as_deref() != (!input.is_empty()).then_some(*input) {
                match undo.as_mut() {
                    Some(list) if list.len() < 500 => list.push((*key, was)),
                    _ => {
                        undo = None;
                        break;
                    }
                }
            }
        }
        let formats: Vec<(Key, Option<String>)> = match undo {
            Some(_) => touched.iter().map(|k| (*k, book.cell_format(*k))).collect(),
            None => Vec::new(),
        };
        drop(inputs);
        let applied = if incremental {
            self.book.apply_batch_incremental(ops, clock, seed, &mut index).map(|(diff, _, work)| (diff, Some(work)))
        } else {
            self.book.apply_batch(ops, clock, seed).map(|(diff, _)| (diff, None))
        };
        let (diff, work) = match applied {
            Ok(applied) => applied,
            Err(e) => {
                let mut out = refusal(&e);
                out["poisoned"] = json!(true);
                return Ok(out);
            }
        };
        let book = &self.book;
        // change data: the written cells, the moved values, and the anchors before and after
        // (without kept shapes) or those whose spill shape changed
        let recomputed: BTreeSet<Key> = diff.recomputed_dependents.iter().map(|c| (c.sheet_id, c.row, c.col)).collect();
        let mut keys = touched.clone();
        keys.extend(diff.changed_inputs.iter().map(|c| (c.sheet_id, c.row, c.col)));
        keys.extend(recomputed.iter().copied());
        // On the incremental path no anchor outside the written cells changed
        // its area (a reshape falls back to the full pass).
        let partial = work.is_some_and(|w| w.incremental);
        let (mut spills, reshaped, shapes_read) = match &kept.spills {
            Some(before) if partial => {
                let after = before.iter().filter(|(k, _)| !touched.contains(k)).map(|(k, s)| (*k, *s)).collect();
                (after, Some(BTreeSet::new()), 0)
            }
            None => {
                keys.extend(anchors);
                keys.extend(book.anchors());
                (BTreeMap::new(), None, 0)
            }
            Some(before) => {
                let (after, read) = book.spill_shapes(&touched);
                let mut reshaped: BTreeSet<Key> = after.iter().filter(|(k, s)| before.get(k) != Some(s)).map(|(k, _)| *k).collect();
                reshaped.extend(before.keys().filter(|k| !touched.contains(k) && !after.contains_key(k)));
                keys.extend(reshaped.iter().copied());
                (after, Some(reshaped), read)
            }
        };
        #[cfg(feature = "work_counters")]
        // the engine's value maps, each of the whole book before and after, the fingerprinted
        // states before, the spill shapes read after, then the states read after
        let cells_read = match work.and_then(|w| w.cells_read) {
            Some(read) => read,
            None => 2 * (stored_before + stored_cells(book)),
        } + old.len() + shapes_read + keys.len();
        #[cfg(not(feature = "work_counters"))]
        let _ = shapes_read;
        let empty = fingerprint(&CellState::empty());
        let (mut count, mut cells) = (0, Vec::new());
        for key in keys {
            let state = book.state_at(key);
            if let Some(shape) = state.spill {
                if reshaped.is_none() || touched.contains(&key) {
                    spills.insert(key, shape);
                }
            }
            let now = fingerprint(&state);
            let changed = match old.get(&key) {
                Some(was) => *was != now,
                None => recomputed.contains(&key) || reshaped.as_ref().is_some_and(|r| r.contains(&key)) || now != empty,
            };
            if changed {
                count += 1;
                if count <= MAX_CHANGE_CELLS {
                    cells.push(state.to_json(key));
                }
            }
        }
        // the limit counts: moved by the written cells alone when no spill changed shape, none of
        // them is part of a larger array, and no row or column format can fill a cleared cell
        let counts = counts_before.zip(reshaped.as_ref()).filter(|(_, r)| r.is_empty()).and_then(|(((c, f, tabs), before), _)| {
            let after: Option<Vec<(bool, bool)>> = touched.iter().map(|k| book.limit_count_at(*k)).collect();
            let (mut c, mut f) = (c as isize, f as isize);
            for ((cell_was, formula_was), (cell_now, formula_now)) in before.into_iter().zip(after?) {
                c += cell_now as isize - cell_was as isize;
                f += formula_now as isize - formula_was as isize;
            }
            Some(((c as usize, f as usize, tabs), true))
        });
        debug_assert!(counts.is_none_or(|(c, _)| c == book.workbook.limit_counts()), "kept limit counts");
        debug_assert_eq!(
            spills,
            book.anchors().into_iter().filter_map(|k| book.state_at(k).spill.map(|s| (k, s))).collect::<BTreeMap<_, _>>(),
            "kept spill shapes"
        );
        // the digest: only the blocks of a written cell or of a moved value can change
        let (blocks, _hashed) = match blocks {
            Some(mut blocks) => {
                let dirty = touched
                    .iter()
                    .copied()
                    .chain(diff.changed_inputs.iter().chain(&diff.recomputed_dependents).map(|c| (c.sheet_id, c.row, c.col)))
                    .map(|(s, r, _)| (s, digest::block_of(r)))
                    .collect();
                let hashed = digest::rehash(book, &mut blocks, dirty);
                (blocks, hashed)
            }
            None => digest::blocks(book),
        };
        debug_assert_eq!(blocks, digest::blocks(book).0, "kept digest blocks");
        self.book.kept.spills = Some(spills);
        self.book.kept.blocks = Some(blocks);
        self.book.kept.index = index;
        if let Some(counts) = counts {
            let _ = self.book.kept.counts.set(counts);
        }
        let book = &self.book;
        #[cfg(feature = "work_counters")]
        {
            self.work = work_record(request, book, cells_read, _hashed, work);
        }
        drop(old);
        let mut changes = json!({"tx": diff.tx_id.to_string(), "structure": []});
        if count > MAX_CHANGE_CELLS {
            changes["cells"] = Value::Null;
            changes["truncated"] = json!(true);
        } else {
            changes["cells"] = json!(cells);
        }
        // undo as transition_cells orders it: clears, writes, then formats
        let catalog: BTreeMap<u32, String> = book.sheet_catalog().into_iter().collect();
        let previous = undo.and_then(|list| {
            let entry = |k: &Key, input: &str| catalog.get(&k.0).map(|tab| json!({"ref": canonical(tab, k.1, k.2), "input": input}));
            let mut out: Vec<Value> = list.iter().filter(|(_, w)| w.is_none()).filter_map(|(k, _)| entry(k, "")).collect();
            out.extend(list.iter().filter_map(|(k, w)| w.as_deref().and_then(|w| entry(k, w))));
            for (k, was) in formats {
                if out.len() > 500 {
                    break;
                }
                if book.cell_format(k) != was {
                    if let Some(tab) = catalog.get(&k.0) {
                        out.push(json!({"op": "setFormat", "ref": canonical(tab, k.1, k.2),
                            "format": was.map(|f| format_name(&f)).unwrap_or_else(|| "General".into())}));
                    }
                }
            }
            (out.len() <= 500).then_some(out)
        });
        self.written(request, diff, delta, changes, count, json!(previous), &touched, false)
    }

    /// A committed write's response: the diff (null when `diffLimit` cuts it),
    /// the change data, the uncut counts and the workbook's limit counts.
    #[allow(clippy::too_many_arguments)]
    fn written(&self, request: &Value, diff: MutationDiff, delta: Value, changes: Value, count: usize,
        previous: Value, touched: &BTreeSet<Key>, structural: bool) -> Result<Value> {
        let (inputs, recomputed) = (diff.changed_inputs.len(), diff.recomputed_dependents.len());
        let mut size = Counter(0);
        serde_json::to_writer(&mut size, &(&diff.changed_inputs, &diff.recomputed_dependents)).map_err(|_| INVALID)?;
        let tx = diff.tx_id.to_string();
        let diff_bytes = size.0 + tx.len() + r#"{"changed_inputs":,"recomputed_dependents":,"tx_id":""}"#.len() - 3;
        let cut = request["diffLimit"].as_u64().is_some_and(|limit| (inputs + recomputed) as u64 > limit);
        let diff = if cut {
            Value::Null
        } else {
            json!({"changed_inputs": diff.changed_inputs, "recomputed_dependents": diff.recomputed_dependents, "tx_id": tx})
        };
        let (cells, formulas, sheets) = self.book.limit_counts();
        Ok(json!({"diff": diff, "delta": delta, "changes": changes, "previous": previous,
            "touched": touched, "structural": structural,
            "counts": {"inputs": inputs, "recomputed": recomputed, "cells": count}, "diffBytes": diff_bytes,
            "after": {"cells": cells, "formulaCells": formulas, "sheets": sheets}}))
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

const MAX_CSV_RECORDS: usize = 1_048_576;
const MAX_CSV_FIELDS: usize = 16_384;

/// RFC 4180 with a comma separator: `(row, column, text)` of every nonempty
/// field, one-based. Records end with CRLF, LF or a lone CR outside quotes.
fn parse_csv(bytes: &[u8]) -> Result<Vec<(i32, i32, String)>> {
    Ok(csv_fields(bytes, false)?
        .into_iter()
        .map(|(r, c, v)| (r as i32 + 1, c as i32 + 1, v))
        .collect())
}

/// RFC 4180 fields `(record, field, text)`, zero-based; empty fields only
/// with `empty` (importCsv clears with them).
fn csv_fields(bytes: &[u8], empty: bool) -> Result<Vec<(usize, usize, String)>> {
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
        if empty || !value.is_empty() {
            cells.push((record, field, value));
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

    #[test]
    fn xlsx_imported_literals_and_dates_round_trip_on_undo_and_revert() {
        use ironcalc::base::types::Cell;
        use ironcalc::base::Model;
        use ironcalc::export::save_xlsx_to_writer_with_calc;
        use ironcalc::import::CalcProperties;
        use std::io::Cursor;

        let mut model = Model::new_empty("Book1", "en", "UTC", "en").unwrap();
        let mut iso_date = model.get_style_for_cell(0, 1, 1).unwrap();
        iso_date.num_fmt = "yyyy-mm-dd".to_string();
        model.set_cell_style(0, 20, 1, &iso_date).unwrap();
        let iso_idx = model.get_cell_style_index(0, 20, 1).unwrap();

        let mut dmy_date = model.get_style_for_cell(0, 1, 1).unwrap();
        dmy_date.num_fmt = "dd/mm/yyyy".to_string();
        model.set_cell_style(0, 20, 2, &dmy_date).unwrap();
        let dmy_idx = model.get_cell_style_index(0, 20, 2).unwrap();

        model.workbook.worksheets[0].sheet_data = Default::default();
        for (row, text) in [
            (1, "00123"),
            (2, "TRUE"),
            (3, "#N/A"),
            (4, "=not_a_formula"),
            (5, "=1+"),
            (6, "+foo"),
            (7, "2026-03-05"),
            (8, "hello"),
        ] {
            let si = model.workbook.shared_strings.len() as i32;
            model.workbook.shared_strings.push(text.to_string());
            model.workbook.worksheets[0]
                .sheet_data
                .set_cell(row, 1, Cell::SharedString { si, s: 0 });
        }
        model.workbook.worksheets[0]
            .sheet_data
            .set_cell(9, 1, Cell::NumberCell { v: 46082.75, s: iso_idx });
        model.workbook.worksheets[0]
            .sheet_data
            .set_cell(10, 1, Cell::NumberCell { v: 46082.75, s: dmy_idx });

        let xlsx = save_xlsx_to_writer_with_calc(&model, &CalcProperties::default(), Cursor::new(Vec::new()))
            .unwrap()
            .into_inner();

        let mut s = Sessions::default();
        let opened: Value = serde_json::from_slice(&s.call(
            json!({"op": "open", "clock_ms": "1704067200000", "seed": "7"}).to_string().as_bytes(),
            &xlsx,
        ))
        .unwrap();
        let handle = opened["ok"]["handle"].as_str().unwrap().to_string();
        let base = opened["ok"]["base"].clone();
        let read_grid = |s: &mut Sessions, h: &str| {
            call(s, json!({"op": "read", "handle": h, "ref": "A1:A10", "limit": 100,
                "formulas": true, "display": true, "formats": true, "spills": true}))
        };
        let initial = read_grid(&mut s, &handle);

        // Cell-only apply2 + previous undo
        let overwrite: Vec<Value> = (1..=10)
            .map(|r| json!({"ref": format!("A{r}"), "input": "edited"}))
            .collect();
        let edited = call(&mut s, json!({"op": "apply2", "handle": handle,
            "clock_ms": "1704067200000", "seed": "8", "entries": overwrite, "unbounded": false}));
        assert!(edited["ok"]["refused"].is_null(), "{edited}");
        let prev = edited["ok"]["previous"].clone();
        let undone = call(&mut s, json!({"op": "apply2", "handle": handle,
            "clock_ms": "1704067200000", "seed": "9", "entries": prev, "unbounded": false}));
        assert!(undone["ok"]["refused"].is_null(), "{undone}");
        assert_eq!(read_grid(&mut s, &handle), initial);

        // Structural mutation + revertTo(tx 0) via restore + transition + apply2
        let mutated = call(&mut s, json!({"op": "apply2", "handle": handle,
            "clock_ms": "1704067200000", "seed": "10",
            "entries": [{"op": "deleteRows", "ref": "1:5"}, {"ref": "A4", "input": "8%"}],
            "unbounded": false}));
        assert!(mutated["ok"]["refused"].is_null(), "{mutated}");
        let tx0: Value = serde_json::from_slice(&s.call(
            json!({"op": "restore", "base": base, "deltas": []}).to_string().as_bytes(),
            &xlsx,
        ))
        .unwrap();
        let tx0_handle = tx0["ok"]["handle"].as_str().unwrap().to_string();
        let transition = call(&mut s, json!({"op": "transition", "handle": handle, "target": tx0_handle}));
        assert!(transition["ok"].is_array(), "{transition}");
        let reverted = call(&mut s, json!({"op": "apply2", "handle": handle,
            "clock_ms": "1704067200000", "seed": "11", "entries": transition["ok"], "unbounded": true}));
        assert!(reverted["ok"]["refused"].is_null(), "{reverted}");
        assert_eq!(read_grid(&mut s, &handle), initial);

        // Export and re-check that ordinary string "hello" at A8 kept quote_prefix == false
        let exported = s.call(json!({"op": "export", "handle": handle}).to_string().as_bytes(), &[]);
        let reloaded = ironcalc::import::load_from_xlsx_bytes(&exported, "workbook", "en", "UTC").unwrap();
        let a8_style = reloaded.worksheets[0].cell(8, 1).unwrap().get_style();
        assert!(!reloaded.styles.cell_xfs[a8_style as usize].quote_prefix);
    }

    #[test]
    fn m11_seed_1348765823695512457_defined_name_ref_serialization() {
        let mut s = Sessions::default();
        let started = call(&mut s, json!({"op": "create", "clock_ms": "1704067200000", "seed": "7"}));
        let handle = started["ok"]["handle"].as_str().unwrap().to_string();
        let batches = [
            json!([{"ref": "'Sheet1'!A14", "input": "=MAX(E24:G28)"}]),
            json!([{"ref": "'Sheet1'!F9", "input": "=$A$23*$D$7*C13"}]),
            json!([{"ref": "'Sheet1'!B2", "input": "327"}]),
            json!([{"op": "insertColumns", "ref": "'Sheet1'!A:A"}]),
            json!([{"op": "moveSheet", "sheet": "Sheet1", "index": 0}]),
            json!([{"ref": "'Sheet1'!C13", "input": "=SUM(H15:J22)+COUNT(F11:H11)"}]),
            json!([
                {"op": "addSheet", "name": "Q Sales 1", "index": 0},
                {"op": "defineName", "name": "nm_block1", "scope": "Q Sales 1", "definition": "='Q Sales 1'!$F$18:$F$23"},
                {"op": "defineName", "name": "nm_base4", "scope": "Q Sales 1", "definition": "='Q Sales 1'!$F$18"},
                {"op": "deleteColumns", "ref": "'Sheet1'!I:J"}
            ]),
            json!([{"op": "deleteColumns", "ref": "'Sheet1'!A:B"}]),
            json!([
                {"op": "defineName", "name": "nm_cap2", "scope": null, "definition": "='Q Sales 1'!$B$12:$C$13"},
                {"ref": "'Sheet1'!F9", "input": "166"},
                {"ref": "'Sheet1'!F30", "input": "74"},
                {"ref": "'Sheet1'!C23", "input": "=SEQUENCE(3,1)"}
            ]),
            json!([{"ref": "'Q Sales 1'!H16", "input": "=H21*$B$28*AVERAGE(F25:F25)"}]),
            json!([{"op": "defineName", "name": "nm_rate4", "scope": null, "definition": "='Sheet1'!$B$7"}]),
            json!([{"ref": "'Sheet1'!H13", "input": "Plan"}]),
            json!([{"op": "defineName", "name": "nm_rate1", "scope": null, "definition": "='Q Sales 1'!$A$2:$A$5"}]),
            json!([{"ref": "'Q Sales 1'!G26", "input": "179"}]),
            json!([
                {"op": "insertColumns", "ref": "'Sheet1'!C:C"},
                {"op": "insertRows", "ref": "'Sheet1'!8:9"},
                {"op": "defineName", "name": "nm_base4", "scope": null, "definition": "='Sheet1'!$B$3:$C$8"}
            ]),
            json!([
                {"ref": "'Sheet1'!H27", "input": "=SUM(26:26)"},
                {"op": "renameSheet", "sheet": "Q Sales 1", "name": "Plan 2"},
                {"op": "deleteColumns", "ref": "'Plan 2'!F:G"},
                {"op": "deleteRows", "ref": "'Sheet1'!19:19"}
            ]),
        ];
        let mut last_prev = Value::Null;
        let mut before_batch15 = Value::Null;
        for (i, entries) in batches.iter().enumerate() {
            if i == 15 {
                before_batch15 = state(&mut s, &handle);
            }
            let r = call(&mut s, json!({"op": "apply2", "handle": handle, "clock_ms": "1704067200000",
                "seed": (i + 1).to_string(), "entries": entries, "unbounded": false}));
            assert!(r["ok"]["refused"].is_null(), "batch {i}: {r}");
            last_prev = r["ok"]["previous"].clone();
        }
        let inspected = call(&mut s, json!({"op": "inspect", "handle": handle}));
        let names = inspected["ok"]["names"].as_array().unwrap();
        let find_def = |name: &str, scope: Value| {
            names
                .iter()
                .find(|n| n["name"] == name && n["scope"] == scope)
                .and_then(|n| n["definition"].as_str())
                .unwrap()
        };
        assert_eq!(find_def("nm_base4", json!(2)), "'Plan 2'!#REF!");
        assert_eq!(find_def("nm_block1", json!(2)), "'Plan 2'!#REF!");
        assert_eq!(find_def("nm_cap2", Value::Null), "'Plan 2'!$B$12:$C$13");
        assert_eq!(find_def("nm_rate1", Value::Null), "'Plan 2'!$A$2:$A$5");

        let undone = call(&mut s, json!({"op": "apply2", "handle": handle, "clock_ms": "1704067200000",
            "seed": "99", "entries": last_prev, "unbounded": false}));
        assert!(undone["ok"]["refused"].is_null(), "{undone}");
        assert_eq!(state(&mut s, &handle)[0], before_batch15[0]);
        assert_eq!(state(&mut s, &handle)[1], before_batch15[1]);
    }
}

#[cfg(test)]
mod recalc_tests {
    use super::Sessions;
    use serde_json::{json, Value};

    fn raw(s: &mut Sessions, request: &Value, file: &[u8]) -> Vec<u8> {
        s.call(request.to_string().as_bytes(), file)
    }

    fn handle(s: &mut Sessions) -> String {
        let started: Value = serde_json::from_slice(&raw(s, &json!({"op": "create", "clock_ms": "1704067200000", "seed": "7"}), &[])).unwrap();
        started["ok"]["handle"].as_str().unwrap().to_string()
    }

    fn writes(h: &str) -> Vec<(Value, &'static [u8])> {
        let at = |seed: u32, mut r: Value| {
            r["handle"] = json!(h);
            r["clock_ms"] = json!("1704067200000");
            r["seed"] = json!(seed.to_string());
            r
        };
        vec![
            (at(1, json!({"op": "apply2", "unbounded": false, "entries": [{"ref": "A1", "input": "2"}, {"ref": "B1", "input": "=SEQUENCE(A1)*RAND()"}]})), b""),
            (at(2, json!({"op": "import", "ref": "C1", "diffLimit": 0})), b"1,=A1+1\n=B2*2,x\n"),
            (at(3, json!({"op": "apply2", "unbounded": false, "entries": [{"op": "insertRows", "ref": "1:1"}, {"ref": "A1", "input": "=NOW()"}]})), b""),
            (at(4, json!({"op": "apply2", "unbounded": false, "entries": [{"ref": "Nope!A1", "input": "1"}]})), b""),
            (at(5, json!({"op": "apply2", "unbounded": true, "diffLimit": 10000, "entries": [{"ref": "A2", "input": "3"}]})), b""),
        ]
    }

    /// M13 §5 R1: every recalculation mode gives today's reply bytes and digest.
    #[test]
    fn every_mode_answers_the_same_bytes() {
        let mut runs = Vec::new();
        for mode in [None, Some("full"), Some("incremental")] {
            let mut s = Sessions::default();
            let h = handle(&mut s);
            let mut out = Vec::new();
            for (mut request, file) in writes(&h) {
                if let Some(mode) = mode {
                    request["recalc"] = json!(mode);
                }
                out.push(raw(&mut s, &request, file));
                out.push(raw(&mut s, &json!({"op": "digest", "handle": h}), &[]));
            }
            runs.push(out);
        }
        assert!(String::from_utf8_lossy(&runs[0][0]).contains("\"delta\""));
        assert_eq!(runs[0], runs[1]);
        assert_eq!(runs[0], runs[2]);
    }

    #[test]
    fn an_unknown_mode_is_invalid_and_commits_nothing() {
        let mut s = Sessions::default();
        let h = handle(&mut s);
        let digest = raw(&mut s, &json!({"op": "digest", "handle": h}), &[]);
        for bad in [json!("partial"), json!(true), json!(["full"])] {
            for (mut request, file) in writes(&h).into_iter().take(2) {
                request["recalc"] = bad.clone();
                assert_eq!(raw(&mut s, &request, file), br#"{"error":"InvalidRequest"}"#.to_vec());
            }
        }
        assert_eq!(raw(&mut s, &json!({"op": "digest", "handle": h}), &[]), digest);
        let (request, file) = writes(&h).remove(0);
        let reply: Value = serde_json::from_slice(&raw(&mut s, &request, file)).unwrap();
        assert_eq!(reply["ok"]["delta"]["tx_id"], json!("1"));
    }

    /// M13 §5 W1: without the test feature the engine refuses `work`.
    #[cfg(not(feature = "work_counters"))]
    #[test]
    fn production_refuses_work() {
        let mut s = Sessions::default();
        let h = handle(&mut s);
        let (request, file) = writes(&h).remove(0);
        raw(&mut s, &request, file);
        assert_eq!(raw(&mut s, &json!({"op": "work", "handle": h}), &[]), br#"{"error":"InvalidRequest"}"#.to_vec());
    }

    /// M13 §5 W1: the counters of the last committed write; none of these
    /// writes can take the incremental path.
    #[cfg(feature = "work_counters")]
    #[test]
    fn work_counts_the_last_committed_write() {
        let mut s = Sessions::default();
        let h = handle(&mut s);
        let work = |s: &mut Sessions| -> Value { serde_json::from_slice::<Value>(&raw(s, &json!({"op": "work", "handle": h}), &[])).unwrap()["ok"].clone() };
        assert_eq!(work(&mut s), Value::Null);
        let mut seen = Vec::new();
        for (i, (mut request, file)) in writes(&h).into_iter().enumerate() {
            request["recalc"] = json!(if i % 2 == 0 { "incremental" } else { "full" });
            let reply: Value = serde_json::from_slice(&raw(&mut s, &request, file)).unwrap();
            let w = work(&mut s);
            if reply["ok"]["refused"].is_null() {
                assert_eq!(w["modes"], json!(["full", "incremental"]));
                assert_eq!(w["path"], json!("full"));
                // a new workbook has never been evaluated; the others are structural
                let fallback = ["not-evaluated", "not-requested", "structural", "", "structural"][i];
                assert_eq!(w["fallback"], json!(fallback));
                assert_eq!(w["evaluated"], reply["ok"]["after"]["formulaCells"]);
                assert_eq!(w["indexEntries"].as_u64().unwrap() > 0, i == 0, "{w}");
                assert!(w["cellsRead"].as_u64().unwrap() > 0 && w["cellsHashed"].as_u64().unwrap() > 0, "{w}");
            } else {
                assert_eq!(&w, seen.last().unwrap(), "a refused write keeps the last committed record");
            }
            seen.push(w);
        }
        assert_eq!(raw(&mut s, &json!({"op": "work", "handle": "nope"}), &[]), br#"{"error":"StaleHandle"}"#.to_vec());
    }

    /// DAV-25 PR 5 with the v2 digest (PR 7): after every write the kept
    /// blocks equal a fresh hash and the digests equal those of a twin session
    /// that only ever asks for the full path, whatever path each write took:
    /// leaf edits, a spill that grows and shrinks (a late fallback), a
    /// volatile cell, and full writes between incremental ones.
    #[cfg(feature = "work_counters")]
    #[test]
    fn the_incremental_path_keeps_the_digest_blocks() {
        let mut s = Sessions::default();
        let (inc, full) = (handle(&mut s), handle(&mut s));
        let mut setup: Vec<Value> = (1..=200).map(|r| json!({"ref": format!("A{r}"), "input": r.to_string()})).collect();
        setup.extend((1..=200).map(|r| json!({"ref": format!("B{r}"), "input": format!("=A{r}*2")})));
        setup.push(json!({"ref": "D1", "input": "=SEQUENCE(A1+2)"}));
        setup.push(json!({"ref": "E1", "input": "=SUM(A1:A200)"}));
        setup.push(json!({"ref": "F70", "input": "=RAND()+B5"}));
        setup.push(json!({"ref": "G150", "input": "=B5+D2"}));
        let edits: Vec<(Value, &str)> = vec![
            (json!(setup), "incremental"),
            (json!([{"ref": "A5", "input": "50"}]), "incremental"),
            (json!([{"ref": "A1", "input": "70"}]), "incremental"),
            (json!([{"ref": "A1", "input": "2"}]), "incremental"),
            (json!([{"ref": "A130", "input": "7"}]), "full"),
            (json!([{"ref": "A131", "input": "8"}]), "incremental"),
            (json!([{"ref": "A5", "input": ""}]), "incremental"),
            (json!([{"ref": "B200", "input": "=A200*3"}, {"ref": "A66", "input": "-1"}]), "incremental"),
        ];
        let mut paths = Vec::new();
        for (i, (entries, mode)) in edits.into_iter().enumerate() {
            for (h, mode) in [(&inc, mode), (&full, "full")] {
                let request = json!({"op": "apply2", "handle": h, "clock_ms": "1704067200000", "seed": (i + 3).to_string(),
                    "unbounded": false, "entries": entries, "recalc": mode});
                let reply: Value = serde_json::from_slice(&raw(&mut s, &request, &[])).unwrap();
                assert!(reply["ok"]["refused"].is_null(), "{reply}");
            }
            let w: Value = serde_json::from_slice::<Value>(&raw(&mut s, &json!({"op": "work", "handle": inc}), &[])).unwrap()["ok"].clone();
            paths.push((w["path"].as_str().unwrap().to_string(), w["fallback"].as_str().map(str::to_string)));
            let digest = |s: &mut Sessions, h: &str, version: Value| raw(s, &json!({"op": "digest", "handle": h, "version": version}), &[]);
            let kept = digest(&mut s, &inc, Value::Null);
            assert_eq!(kept, digest(&mut s, &full, Value::Null), "write {i}: v2 digest against the full path");
            assert_eq!(digest(&mut s, &inc, json!(1)), digest(&mut s, &full, json!(1)), "write {i}: v1 digest");
            s.books.get_mut(&inc).unwrap().book.kept.blocks = None;
            assert_eq!(digest(&mut s, &inc, Value::Null), kept, "write {i}: kept blocks against a fresh hash");
        }
        assert!(paths.iter().filter(|(p, _)| p == "incremental").count() >= 3, "{paths:?}");
        assert!(paths.iter().any(|(_, f)| f.as_deref() == Some("reshaped")), "{paths:?}");
    }

    /// DAV-25: a leaf edit asked to be incremental takes the incremental path
    /// and evaluates its cone alone; the same edit asked to be full does not.
    #[cfg(feature = "work_counters")]
    #[test]
    fn a_leaf_edit_takes_the_incremental_path() {
        let mut s = Sessions::default();
        let h = handle(&mut s);
        let work = |s: &mut Sessions| -> Value { serde_json::from_slice::<Value>(&raw(s, &json!({"op": "work", "handle": h}), &[])).unwrap()["ok"].clone() };
        let write = |s: &mut Sessions, entries: Value, mode: &str| {
            let request = json!({"op": "apply2", "handle": h, "clock_ms": "1704067200000", "seed": "3",
                "unbounded": false, "entries": entries, "recalc": mode});
            let reply: Value = serde_json::from_slice(&raw(s, &request, &[])).unwrap();
            assert!(reply["ok"]["refused"].is_null(), "{reply}");
        };
        let mut setup = Vec::new();
        for row in 1..=20 {
            setup.push(json!({"ref": format!("A{row}"), "input": row.to_string()}));
            setup.push(json!({"ref": format!("B{row}"), "input": format!("=A{row}*2")}));
        }
        write(&mut s, json!(setup), "incremental");
        write(&mut s, json!([{"ref": "A5", "input": "50"}]), "incremental");
        let w = work(&mut s);
        assert_eq!((w["path"].clone(), w["fallback"].clone(), w["evaluated"].clone()), (json!("incremental"), Value::Null, json!(1)), "{w}");
        assert_eq!(w["indexEntries"], json!(20));
        write(&mut s, json!([{"ref": "A6", "input": "60"}]), "full");
        let w = work(&mut s);
        assert_eq!((w["path"].clone(), w["fallback"].clone(), w["indexEntries"].clone()), (json!("full"), json!("not-requested"), json!(0)), "{w}");
    }

    /// DAV-25 PR 5 (M13 §11, M9): a recursive LAMBDA at Excel's limit
    /// (n = 340) started by a leaf edit runs in the partial pass and answers.
    #[cfg(feature = "work_counters")]
    #[test]
    fn a_leaf_edit_starts_a_lambda_recursion_in_the_partial_pass() {
        let mut s = Sessions::default();
        let h = handle(&mut s);
        let write = |s: &mut Sessions, entries: Value, mode: &str| {
            let request = json!({"op": "apply2", "handle": h, "clock_ms": "1704067200000", "seed": "3",
                "unbounded": false, "entries": entries, "recalc": mode});
            let reply: Value = serde_json::from_slice(&raw(s, &request, &[])).unwrap();
            assert!(reply["ok"]["refused"].is_null(), "{reply}");
            serde_json::from_slice::<Value>(&raw(s, &json!({"op": "work", "handle": h}), &[])).unwrap()["ok"].clone()
        };
        let mut setup = vec![
            json!({"ref": "B1", "input": "1"}),
            json!({"ref": "A1", "input": "=LET(f,LAMBDA(f,n,IF(n=0,0,f(f,n-1)+1)),f(f,B1))"}),
        ];
        setup.extend((1..=10).map(|i| json!({"ref": format!("C{i}"), "input": format!("={i}+1")})));
        write(&mut s, json!(setup), "full");
        let w = write(&mut s, json!([{"ref": "B1", "input": "340"}]), "incremental");
        assert_eq!((w["path"].clone(), w["evaluated"].clone()), (json!("incremental"), json!(1)), "{w}");
        let read: Value = serde_json::from_slice(&raw(&mut s, &json!({"op": "read", "handle": h, "ref": "A1", "limit": 10, "formulas": false}), &[])).unwrap();
        assert_eq!(read["ok"]["values"][0][0], json!(["number", format!("{:016x}", 340f64.to_bits())]), "{read}");
    }
}
