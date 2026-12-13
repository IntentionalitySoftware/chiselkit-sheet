//! M6: a generated, closed workbook application.
//!
//! [`generate`] checks an authored workbook and its declarative
//! `app.facade.json` against the live engine and emits a self-contained
//! bundle. [`Facade`] runs a bundle: it owns the workbook privately and
//! exposes only the declared domain tools and `trace_cell` over their KPIs.
//! There is no coordinate, edit or patch input anywhere on its surface. Every
//! write is one M4 semantic patch through a `p` or `n` binding, and every
//! committed transaction, the load included, is an M2 `RowDelta` the host
//! journals and replays.

pub mod exact;
mod spec;

use std::collections::BTreeMap;

use engine_core::{CellValue, Edit, RowDelta, Workbook};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use serde_json::value::RawValue;
use spec::{Binding, Refusal, Spec, ToolDef, TRACE};

/// The bundle format this crate writes and runs.
pub const FORMAT: &str = "chiselkit-facade/1";

/// The largest load row (journal row 1) a bundle may have: 7 MiB, under
/// Durable Object SQLite's 8 MB value limit.
pub const MAX_LOAD_ROW: usize = 7 * 1024 * 1024;

/// Excel's cell text limit, in UTF-16 code units.
pub const MAX_CELL_TEXT: usize = 32_767;

/// The largest result a write may answer, in bytes of its MCP
/// `CallToolResult` JSON: a larger one is [`Outcome::ResultTooLarge`], found
/// before the result is serialized. Serializing and framing a result takes
/// about 6.5 times its size in WASM memory, so 10 MiB keeps a write well
/// within a 128 MB Worker isolate.
pub const MAX_RESULT: usize = 10 * 1024 * 1024;

/// A typed refusal: `code` is one of `InvalidBook`, `InvalidFacade`,
/// `UndeclaredExtent`, `BudgetExceeded`, `BudgetUnverified`, `LoadRejected`,
/// `LoadRowTooLarge`, `InvalidBundle`, `InvalidJournal`, `BundleMismatch`,
/// `MigrationFailed` or `SnapshotMismatch`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FacadeError {
    pub code: &'static str,
    pub message: String,
}

impl FacadeError {
    fn new(code: &'static str, message: impl Into<String>) -> Self {
        FacadeError {
            code,
            message: message.into(),
        }
    }

    /// `{"code":...,"message":...}` on one line.
    pub fn to_json(&self) -> String {
        json!({"code": self.code, "message": self.message}).to_string()
    }
}

impl std::fmt::Display for FacadeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for FacadeError {}

/// An authored workbook: M3 sheets, workbook-scoped names and cells.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Book {
    sheets: Vec<(u32, String)>,
    names: Vec<(String, String)>,
    cells: Vec<(u32, i32, i32, String)>,
}

impl Book {
    fn load_ops(&self) -> Vec<Edit> {
        self.cells
            .iter()
            .map(|(sheet_id, row, col, input)| Edit::Set {
                sheet_id: *sheet_id,
                row: *row,
                col: *col,
                input: input.clone(),
            })
            .collect()
    }
}

/// The generated handler: immutable workbook, schema and tool declarations.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Bundle {
    format: String,
    budget: usize,
    book: Book,
    tools: Vec<Value>,
    digest: String,
}

impl Bundle {
    fn content_digest(budget: usize, book: &Book, tools: &[Value]) -> String {
        let mut text = String::new();
        canonical(&json!([FORMAT, budget, book, tools]), &mut text);
        format!("{:x}", Sha256::digest(text.as_bytes()))
    }

    fn parse(text: &str) -> Result<Bundle, FacadeError> {
        let bundle: Bundle = serde_json::from_str(text)
            .map_err(|e| FacadeError::new("InvalidBundle", format!("not a facade bundle: {e}")))?;
        if bundle.format != FORMAT {
            return Err(FacadeError::new(
                "InvalidBundle",
                format!("unsupported format '{}'", bundle.format),
            ));
        }
        if bundle.digest != Self::content_digest(bundle.budget, &bundle.book, &bundle.tools) {
            return Err(FacadeError::new(
                "InvalidBundle",
                "the bundle digest does not match its content",
            ));
        }
        Ok(bundle)
    }
}

/// The SHA-256 of a bundle's text, lowercase hex: its identity.
pub fn bundle_digest(bundle: &str) -> String {
    format!("{:x}", Sha256::digest(bundle.as_bytes()))
}

/// Key-sorted compact JSON, independent of serde_json's map ordering.
fn canonical(value: &Value, out: &mut String) {
    match value {
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            out.push('{');
            for (i, key) in keys.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(&Value::String(key.clone()).to_string());
                out.push(':');
                canonical(&map[key], out);
            }
            out.push('}');
        }
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                canonical(item, out);
            }
            out.push(']');
        }
        other => out.push_str(&other.to_string()),
    }
}

/// How one argument is written: a resolved M4 patch operation without its input.
#[derive(Debug, Clone)]
enum Op {
    P { sheet: String, label: String },
    N { name: String, row: u64, col: u64 },
}

impl Op {
    fn with_input(&self, input: String) -> Value {
        match self {
            Op::P { sheet, label } => json!(["p", sheet, label, input]),
            Op::N { name, row, col } => json!(["n", name, row, col, input]),
        }
    }
}

/// A KPI resolved against the description: `(sheet index, stable address)`.
type Target = (u32, (u32, i32, i32));

/// The workbook with its bindings resolved against one successful description.
struct Bound {
    book: Workbook,
    ops: Vec<BTreeMap<String, Op>>,
    kpis: BTreeMap<String, Target>,
}

fn engine_code(message: &str, fallback: &'static str) -> FacadeError {
    let code = serde_json::from_str::<Value>(message)
        .ok()
        .and_then(|v| v.get("code").and_then(Value::as_str).map(str::to_string));
    let code = match code.as_deref() {
        Some("BudgetExceeded") => "BudgetExceeded",
        Some("BudgetUnverified") => "BudgetUnverified",
        Some("UndeclaredExtent") => "UndeclaredExtent",
        _ => fallback,
    };
    FacadeError::new(code, message)
}

/// Builds the schema and commits the authored cells as tx 1.
fn load(book: &Book, clock_ms: i64, seed: u64) -> Result<(Workbook, RowDelta), FacadeError> {
    let mut workbook = Workbook::with_schema(&book.sheets, &book.names)
        .map_err(|e| FacadeError::new("LoadRejected", format!("schema: {e}")))?;
    let (_, delta) = workbook
        .apply_batch(book.load_ops(), clock_ms, seed)
        .map_err(|e| FacadeError::new("LoadRejected", format!("load: {e}")))?;
    Ok((workbook, delta))
}

/// Describes the loaded workbook and resolves every stable key to its current
/// handle, failing closed. Generation describes within the requested token
/// budget; a running bundle has already passed that check, so it describes
/// without one and never depends on the tokenizer (absent from WASM).
fn bind(book: Workbook, spec: &Spec, budget: Option<usize>) -> Result<Bound, FacadeError> {
    let text = book
        .describe_model(budget.unwrap_or(usize::MAX))
        .map_err(|e| engine_code(&e, "BudgetExceeded"))?;
    let digest: Value = serde_json::from_str(&text)
        .map_err(|e| FacadeError::new("InvalidFacade", format!("description: {e}")))?;
    let sheets = book.sheet_catalog();
    let entry = |kind: &str,
                 sheet_id: u32,
                 label: &str|
     -> Result<(String, (u32, i32, i32)), FacadeError> {
        let key = json!([kind, sheet_id, label]).to_string();
        let handle = book.resolve_binding(&key).map_err(|e| {
            FacadeError::new(
                "InvalidFacade",
                format!("{key} does not resolve to exactly one described entry: {e}"),
            )
        })?;
        let handle: Value = serde_json::from_str(&handle).unwrap_or_default();
        let (Some(index), Some(sheet)) = (handle[1].as_u64(), handle[2].as_str()) else {
            return Err(FacadeError::new(
                "InvalidFacade",
                format!("{key}: unexpected handle {handle}"),
            ));
        };
        let described = &digest[kind][index as usize];
        let address = (
            described[1].as_u64().unwrap_or(u64::MAX) as u32,
            described[2].as_i64().unwrap_or_default() as i32,
            described[3].as_i64().unwrap_or_default() as i32,
        );
        if described[0].as_str() != Some(label) || address.0 != sheet_id {
            return Err(FacadeError::new(
                "InvalidFacade",
                format!("{key}: the description disagrees with its handle"),
            ));
        }
        Ok((sheet.to_string(), address))
    };
    let mut kpis = BTreeMap::new();
    for (alias, kpi) in &spec.kpis {
        let (_, address) = entry("k", kpi.sheet_id, &kpi.label)?;
        let index = sheets
            .iter()
            .position(|(id, _)| *id == address.0)
            .ok_or_else(|| FacadeError::new("InvalidFacade", format!("{alias}: unknown sheet")))?;
        kpis.insert(alias.clone(), (index as u32, address));
    }
    let mut ops = Vec::new();
    for tool in &spec.tools {
        let mut resolved = BTreeMap::new();
        for (arg, binding) in &tool.writes {
            let what = format!("{}.writes.{arg}", tool.name);
            let op = match binding {
                Binding::P { sheet_id, label } => {
                    let (sheet, _) = entry("p", *sheet_id, label)
                        .map_err(|e| FacadeError::new(e.code, format!("{what}: {}", e.message)))?;
                    Op::P {
                        sheet,
                        label: label.clone(),
                    }
                }
                Binding::N { name, row, col } => {
                    let key = json!(["n", name]).to_string();
                    let handle = book.resolve_binding(&key).map_err(|e| {
                        FacadeError::new(
                            "InvalidFacade",
                            format!("{what}: {name} is not one fixed workbook rectangle: {e}"),
                        )
                    })?;
                    let handle: Value = serde_json::from_str(&handle).unwrap_or_default();
                    let (Some(canonical), Some(rows), Some(cols), Some(writable)) = (
                        handle[1].as_str(),
                        handle[2].as_u64(),
                        handle[3].as_u64(),
                        handle[4].as_bool(),
                    ) else {
                        return Err(FacadeError::new(
                            "InvalidFacade",
                            format!("{what}: unexpected handle {handle}"),
                        ));
                    };
                    if *row >= rows || *col >= cols {
                        return Err(FacadeError::new(
                            "UndeclaredExtent",
                            format!("{what}: offset ({row},{col}) is outside the {rows}x{cols} name {canonical}"),
                        ));
                    }
                    if !writable {
                        return Err(FacadeError::new(
                            "InvalidFacade",
                            format!("{what}: {canonical} includes a formula or spilled cell"),
                        ));
                    }
                    Op::N {
                        name: canonical.to_string(),
                        row: *row,
                        col: *col,
                    }
                }
            };
            resolved.insert(arg.clone(), op);
        }
        ops.push(resolved);
    }
    Ok(Bound { book, ops, kpis })
}

fn parse_book(text: &str) -> Result<Book, FacadeError> {
    serde_json::from_str(text)
        .map_err(|e| FacadeError::new("InvalidBook", format!("book.json: {e}")))
}

/// Generates the bundle for an authored workbook and facade, or refuses it.
///
/// Beyond the grammar, generation loads and describes the workbook, resolves
/// every binding, and dry-runs each write on a scratch copy to learn the one
/// cell the engine resolves it to. It refuses a write to a formula or spilled
/// cell, two arguments of one tool writing the same cell, and a write onto a
/// declared output.
pub fn generate(book_json: &str, facade_json: &str, budget: usize) -> Result<String, FacadeError> {
    let book = parse_book(book_json)?;
    let widest = RowDelta {
        tx_id: 1,
        clock_ms: i64::MIN,
        seed: u64::MAX,
        ops: book.load_ops(),
    };
    let row = serde_json::to_string(&widest)
        .map_err(|e| FacadeError::new("InvalidBook", e.to_string()))?;
    if row.len() > MAX_LOAD_ROW {
        return Err(FacadeError::new(
            "LoadRowTooLarge",
            format!(
                "the load row would be {} bytes, over the {MAX_LOAD_ROW}-byte limit",
                row.len()
            ),
        ));
    }
    let document: Value = serde_json::from_str(facade_json)
        .map_err(|e| FacadeError::new("InvalidFacade", format!("app.facade.json: {e}")))?;
    let mut tools = spec::tools_of(&document)?.to_vec();
    spec::canonical_tools(facade_json, &mut tools)?;
    let spec = spec::parse(&tools)?;
    let (pristine, _) = load(&book, 0, 0)?;
    let bound = bind(pristine, &spec, Some(budget))?;
    let (scratch, _) = load(&book, 0, 0)?;
    let mut scratch = bind(scratch, &spec, Some(budget))?;
    let outputs: BTreeMap<(u32, i32, i32), &String> = bound
        .kpis
        .iter()
        .map(|(alias, (_, address))| (*address, alias))
        .collect();
    let sheets = bound.book.sheet_catalog();
    for (tool, ops) in spec.tools.iter().zip(&bound.ops) {
        let mut cells = BTreeMap::new();
        for (arg, op) in ops {
            let what = format!("{}.writes.{arg}", tool.name);
            let patch = Value::Array(vec![op.with_input("0".into())]).to_string();
            let (_, delta) = scratch
                .book
                .apply_semantic_patch_journaled(&patch, 0, 0)
                .map_err(|e| engine_code(&format!("{what}: {e}"), "InvalidFacade"))?;
            let [Edit::Set {
                sheet_id, row, col, ..
            }] = delta.ops.as_slice()
            else {
                return Err(FacadeError::new(
                    "InvalidFacade",
                    format!("{what}: did not resolve to one cell"),
                ));
            };
            let address = (*sheet_id, *row, *col);
            let index = sheets
                .iter()
                .position(|(id, _)| *id == *sheet_id)
                .unwrap_or_default() as u32;
            let input = bound
                .book
                .cell_input(*sheet_id, *row, *col)
                .map_err(|e| FacadeError::new("InvalidFacade", e))?;
            let value = bound
                .book
                .cell_value(index, *row, *col)
                .map_err(|e| FacadeError::new("InvalidFacade", e))?;
            let literal = match input {
                Some(text) => !text.starts_with('='),
                None => value == CellValue::Blank,
            };
            if !literal {
                return Err(FacadeError::new(
                    "InvalidFacade",
                    format!("{what}: the bound cell is not a literal input"),
                ));
            }
            if let Some(alias) = outputs.get(&address) {
                return Err(FacadeError::new(
                    "InvalidFacade",
                    format!("{what}: writes the declared output {alias}"),
                ));
            }
            if let Some(other) = cells.insert(address, arg) {
                return Err(FacadeError::new(
                    "InvalidFacade",
                    format!("{what}: writes the same cell as {other}"),
                ));
            }
        }
    }
    let digest = Bundle::content_digest(budget, &book, &tools);
    let bundle = Bundle {
        format: FORMAT.into(),
        budget,
        book,
        tools,
        digest,
    };
    serde_json::to_string(&bundle).map_err(|e| FacadeError::new("InvalidFacade", e.to_string()))
}

/// The result of one `tools/call`.
#[derive(Debug, Clone, PartialEq)]
pub enum Outcome {
    /// An MCP `CallToolResult` object, successful or `isError`.
    Result(Value),
    /// The name is not a tool of this handler: JSON-RPC `-32602`.
    UnknownTool,
    /// An argument's number literal denotes no value the host can keep (see
    /// [`exact`]): JSON-RPC `-32602` with this detail.
    InvalidParams(String),
    /// A write whose result would be this many bytes, over [`MAX_RESULT`].
    /// Its transaction is applied to this facade but must not commit: the
    /// host discards the facade and replays its journal.
    ResultTooLarge(usize),
}

/// Counts the bytes of the JSON written to it, and of that JSON embedded in a
/// JSON string (as the result's text content).
#[derive(Default)]
struct Measure {
    raw: usize,
    escaped: usize,
}

impl std::io::Write for Measure {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.raw += bytes.len();
        self.escaped += bytes
            .iter()
            .map(|&b| match b {
                b'"' | b'\\' | 0x08 | 0x0c | b'\n' | b'\r' | b'\t' => 2,
                0..=0x1f => 6,
                _ => 1,
            })
            .sum::<usize>();
        Ok(bytes.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// The size of [`success`]'s result for `structured`, without building it.
fn result_size(structured: &Value) -> usize {
    let mut measure = Measure::default();
    serde_json::to_writer(&mut measure, structured).expect("measuring cannot fail");
    measure.raw
        + measure.escaped
        + r#"{"content":[{"type":"text","text":""}],"structuredContent":}"#.len()
}

fn success(structured: Value) -> Outcome {
    Outcome::Result(json!({
        "content": [{"type": "text", "text": structured.to_string()}],
        "structuredContent": structured,
    }))
}

fn failure(message: impl Into<String>) -> Outcome {
    Outcome::Result(json!({
        "content": [{"type": "text", "text": message.into()}],
        "isError": true,
    }))
}

/// A running generated application over one workbook.
pub struct Facade {
    spec: Spec,
    bound: Bound,
    /// The committed transactions after the first `base`.
    journal: Vec<RowDelta>,
    base: u64,
    /// The clock and seed of the head transaction.
    head: (i64, u64),
    tools: Value,
}

impl Facade {
    fn open(bundle: &str) -> Result<(Bundle, Spec), FacadeError> {
        let bundle = Bundle::parse(bundle)?;
        let spec = spec::parse(&bundle.tools)
            .map_err(|e| FacadeError::new("InvalidBundle", e.to_string()))?;
        Ok((bundle, spec))
    }

    fn assemble(
        spec: Spec,
        bound: Bound,
        journal: Vec<RowDelta>,
        base: u64,
        head: (i64, u64),
    ) -> Facade {
        let aliases: Vec<&String> = spec.kpis.keys().collect();
        let mut tools: Vec<Value> = spec.tools.iter().map(tool_entry).collect();
        tools.push(json!({
            "name": TRACE,
            "description": "Trace the formula lineage of a declared KPI: every node with its formula, \
                            typed value, ordered active reads and leaf transaction.",
            "inputSchema": {
                "type": "object",
                "properties": {"kpi": {"type": "string", "enum": aliases}},
                "required": ["kpi"],
                "additionalProperties": false,
            },
            "annotations": {"readOnlyHint": true, "openWorldHint": false},
        }));
        Facade {
            spec,
            bound,
            journal,
            base,
            head,
            tools: Value::Array(tools),
        }
    }

    /// Runs a bundle on a fresh workbook: the load is tx 1, journaled with
    /// the host's load clock and seed.
    pub fn load(bundle: &str, clock_ms: i64, seed: u64) -> Result<Facade, FacadeError> {
        let (bundle, spec) = Self::open(bundle)?;
        let (book, delta) = load(&bundle.book, clock_ms, seed)?;
        let bound = bind(book, &spec, None)?;
        Ok(Self::assemble(
            spec,
            bound,
            vec![delta],
            0,
            (clock_ms, seed),
        ))
    }

    /// Rebuilds a running application from its complete ordered journal,
    /// each transaction with its recorded clock and seed. The first entry
    /// must be the bundle's own load.
    pub fn restore(bundle: &str, journal: &[RowDelta]) -> Result<Facade, FacadeError> {
        Self::replay_journal(bundle, journal, false)
    }

    /// [`Facade::restore`] onto this bundle's load: the journal's load may be
    /// another bundle's, and every committed edit after it is re-applied in
    /// order. An edit that cannot be re-applied is `MigrationFailed`.
    pub fn restore_rebased(bundle: &str, journal: &[RowDelta]) -> Result<Facade, FacadeError> {
        Self::replay_journal(bundle, journal, true)
    }

    fn replay_journal(
        bundle: &str,
        journal: &[RowDelta],
        rebase: bool,
    ) -> Result<Facade, FacadeError> {
        let (bundle, spec) = Self::open(bundle)?;
        let first = journal
            .first()
            .ok_or_else(|| FacadeError::new("InvalidJournal", "the journal has no load"))?;
        let mut bound = Self::loaded(&bundle, &spec, first, rebase)?;
        let mut head = (first.clock_ms, first.seed);
        Self::replay(&mut bound, &journal[1..], 1, rebase, &mut head)?;
        Ok(Self::assemble(spec, bound, journal.to_vec(), 0, head))
    }

    /// Resumes a running application from a checkpoint of transaction `n`
    /// (see [`Facade::checkpoint`]) on the journal's load, then replays the
    /// journal entries after `n`. The resumed head must have the value digest
    /// `digest`, or this is `SnapshotMismatch` and the host replays the whole
    /// journal instead.
    pub fn resume(
        bundle: &str,
        journal: &[RowDelta],
        checkpoint: &str,
        digest: &str,
        rebase: bool,
    ) -> Result<Facade, FacadeError> {
        let (bundle, spec) = Self::open(bundle)?;
        let first = journal
            .first()
            .ok_or_else(|| FacadeError::new("InvalidJournal", "the journal has no load"))?;
        let mut bound = Self::loaded(&bundle, &spec, first, rebase)?;
        let (base, clock_ms, seed) = bound
            .book
            .resume(checkpoint)
            .map_err(|e| FacadeError::new("SnapshotMismatch", e))?;
        if base < 1 || base > journal.len() as u64 {
            return Err(FacadeError::new(
                "SnapshotMismatch",
                "the checkpoint is not of a committed transaction",
            ));
        }
        let mut head = (clock_ms, seed);
        let facade = Self::assemble(spec, bound, Vec::new(), base, head);
        if facade.state_digest() != digest {
            return Err(FacadeError::new(
                "SnapshotMismatch",
                "the checkpoint does not reproduce its value digest",
            ));
        }
        let Facade {
            spec, mut bound, ..
        } = facade;
        let rest = &journal[base as usize..];
        Self::replay(&mut bound, rest, base, rebase, &mut head)?;
        Ok(Self::assemble(spec, bound, rest.to_vec(), base, head))
    }

    /// The bundle's load, bound, for a journal whose load is `first`.
    fn loaded(
        bundle: &Bundle,
        spec: &Spec,
        first: &RowDelta,
        rebase: bool,
    ) -> Result<Bound, FacadeError> {
        if first.tx_id != 1 {
            return Err(FacadeError::new(
                "InvalidJournal",
                "the journal has no load",
            ));
        }
        if !rebase && first.ops != bundle.book.load_ops() {
            return Err(FacadeError::new(
                "BundleMismatch",
                "the first journal entry is not this bundle's load",
            ));
        }
        let (book, delta) = load(&bundle.book, first.clock_ms, first.seed)?;
        if !rebase && delta != *first {
            return Err(FacadeError::new(
                "InvalidJournal",
                "the load replays differently",
            ));
        }
        bind(book, spec, None)
    }

    /// Re-applies the committed value writes `rows`, transactions `after + 1`
    /// on, each with its recorded clock and seed.
    fn replay(
        bound: &mut Bound,
        rows: &[RowDelta],
        after: u64,
        rebase: bool,
        head: &mut (i64, u64),
    ) -> Result<(), FacadeError> {
        let bad = |message: String| {
            FacadeError::new(
                if rebase {
                    "MigrationFailed"
                } else {
                    "InvalidJournal"
                },
                message,
            )
        };
        for (i, recorded) in rows.iter().enumerate() {
            let tx = after + i as u64 + 1;
            if recorded.tx_id != tx
                || recorded
                    .ops
                    .iter()
                    .any(|op| !matches!(op, Edit::Set { .. }))
            {
                return Err(bad(format!(
                    "entry {tx} is out of order or not a value write"
                )));
            }
            let (_, delta) = bound
                .book
                .apply_batch(recorded.ops.clone(), recorded.clock_ms, recorded.seed)
                .map_err(|e| bad(format!("tx {}: {e}", recorded.tx_id)))?;
            if delta != *recorded {
                return Err(bad(format!("tx {} replays differently", recorded.tx_id)));
            }
            *head = (recorded.clock_ms, recorded.seed);
        }
        Ok(())
    }

    /// [`Facade::restore`] from a JSON array of RowDeltas.
    pub fn restore_json(bundle: &str, journal: &str) -> Result<Facade, FacadeError> {
        let journal: Vec<RowDelta> = serde_json::from_str(journal)
            .map_err(|e| FacadeError::new("InvalidJournal", e.to_string()))?;
        Self::restore(bundle, &journal)
    }

    /// The MCP `tools/list` entries: the declared tools, then `trace_cell`.
    pub fn tools(&self) -> &Value {
        &self.tools
    }

    pub fn is_mutation(&self, name: &str) -> bool {
        self.spec
            .tools
            .iter()
            .any(|t| t.name == name && !t.is_read())
    }

    /// The committed transactions this facade holds: every one, the load
    /// first, unless it was resumed from a checkpoint (see [`Facade::base`]).
    pub fn journal(&self) -> &[RowDelta] {
        &self.journal
    }

    /// How many committed transactions precede [`Facade::journal`].
    pub fn base(&self) -> u64 {
        self.base
    }

    /// The committed transactions after transaction `tx`.
    pub fn journal_since(&self, tx: u64) -> &[RowDelta] {
        let skip = tx.saturating_sub(self.base) as usize;
        &self.journal[skip.min(self.journal.len())..]
    }

    /// The last committed transaction ID.
    pub fn tx(&self) -> u64 {
        self.base + self.journal.len() as u64
    }

    /// The checkpoint of the committed head (see [`Facade::resume`]).
    pub fn checkpoint(&self) -> String {
        self.bound.book.checkpoint(self.head.0, self.head.1)
    }

    /// Calls a tool. Updates commit one transaction with the host's edit
    /// clock and seed; reads, traces and refusals commit nothing.
    pub fn call(&mut self, name: &str, arguments: &Value, clock_ms: i64, seed: u64) -> Outcome {
        self.call_text(name, &arguments.to_string(), clock_ms, seed)
    }

    /// [`Facade::call`] with the arguments object as the client wrote it, so
    /// each number is read exactly from its own literal (see [`exact`]).
    pub fn call_text(&mut self, name: &str, arguments: &str, clock_ms: i64, seed: u64) -> Outcome {
        if name == TRACE {
            return match serde_json::from_str::<Value>(arguments) {
                Ok(Value::Null) => self.trace(&Value::Object(Default::default())),
                Ok(arguments) => self.trace(&arguments),
                Err(_) => failure("invalid arguments: expected an object"),
            };
        }
        let Some(index) = self.spec.tools.iter().position(|t| t.name == name) else {
            return Outcome::UnknownTool;
        };
        let tool = &self.spec.tools[index];
        let arguments: BTreeMap<String, Box<RawValue>> = match serde_json::from_str(arguments) {
            Ok(arguments) => arguments,
            Err(_) if arguments.trim() == "null" => BTreeMap::new(),
            Err(_) => return failure("invalid arguments: expected an object"),
        };
        if let Some(extra) = arguments.keys().find(|k| !tool.props.contains_key(*k)) {
            return failure(format!("invalid arguments: unexpected '{extra}'"));
        }
        if let Some(missing) = tool.required.iter().find(|k| !arguments.contains_key(*k)) {
            return failure(format!("invalid arguments: '{missing}' is required"));
        }
        let mut inputs = Vec::new();
        for (arg, text) in &arguments {
            match tool.props[arg].check(text.get()) {
                Ok(input) => inputs.push((arg, input)),
                Err(Refusal::Schema(why)) => {
                    return failure(format!("invalid arguments: '{arg}': {why}"))
                }
                Err(Refusal::Inexact(why)) => {
                    return Outcome::InvalidParams(format!("'{arg}': {why}"))
                }
            }
        }
        if !tool.is_read() {
            if inputs.is_empty() {
                return failure("invalid arguments: nothing to write");
            }
            if let Some((arg, _)) = inputs.iter().find(|(_, input)| {
                let text = input.strip_prefix('\'').unwrap_or(input);
                text.encode_utf16().count() > MAX_CELL_TEXT
            }) {
                return failure(format!(
                    "CellTooLong: '{arg}' is longer than {MAX_CELL_TEXT} characters, Excel's cell limit"
                ));
            }
            let ops: Vec<Value> = inputs
                .into_iter()
                .map(|(arg, input)| self.bound.ops[index][arg].with_input(input))
                .collect();
            match self.bound.book.apply_semantic_patch_journaled(
                &Value::Array(ops).to_string(),
                clock_ms,
                seed,
            ) {
                Ok((_, delta)) => {
                    self.head = (clock_ms, seed);
                    self.journal.push(delta);
                }
                Err(e) => return failure(e),
            }
        }
        let tool = &self.spec.tools[index];
        let mut values = serde_json::Map::new();
        for alias in &tool.outputs {
            match self.value(alias) {
                Ok(value) => values.insert(alias.clone(), value),
                Err(e) => return failure(e),
            };
        }
        let values = Value::Object(values);
        if !tool.is_read() {
            let size = result_size(&values);
            if size > MAX_RESULT {
                return Outcome::ResultTooLarge(size);
            }
        }
        success(values)
    }

    fn value(&self, alias: &str) -> Result<Value, String> {
        let (index, (_, row, col)) = self.bound.kpis[alias];
        let value = self.bound.book.cell_value(index, row, col)?;
        serde_json::to_value(value).map_err(|e| e.to_string())
    }

    fn trace(&self, arguments: &Value) -> Outcome {
        let kpi = match arguments.as_object() {
            Some(map) if map.len() == 1 => map.get("kpi").and_then(Value::as_str),
            _ => None,
        };
        let Some(&(_, target)) = kpi.and_then(|k| self.bound.kpis.get(k)) else {
            return failure("invalid arguments: expected {\"kpi\": <declared KPI alias>}");
        };
        match self.bound.book.trace_cell(target) {
            Ok(proof) => match serde_json::to_value(proof) {
                Ok(proof) => success(proof),
                Err(e) => failure(e.to_string()),
            },
            Err(e) => failure(e),
        }
    }

    /// The M4 full-state SHA-256 commitment of the committed workbook: one
    /// compact `[sheet_id,row,col,raw_or_null,typed_value]` line per nonblank or
    /// authored cell, sorted by address.
    pub fn state_digest(&self) -> String {
        let book = &self.bound.book;
        let catalog = book.sheet_catalog();
        let mut addresses = book.cell_addresses();
        addresses.sort_unstable();
        addresses.dedup();
        let mut hash = Sha256::new();
        for (s, r, c) in addresses {
            let index = catalog.iter().position(|x| x.0 == s).unwrap_or_default() as u32;
            let value = book.cell_value(index, r, c).unwrap_or(CellValue::Blank);
            let raw = book
                .cell_input(s, r, c)
                .ok()
                .flatten()
                .filter(|v| !v.is_empty());
            if raw.is_some() || value != CellValue::Blank {
                let line = serde_json::to_string(&(s, r, c, raw, value)).unwrap_or_default();
                hash.update(line.as_bytes());
                hash.update(b"\n");
            }
        }
        format!("{:x}", hash.finalize())
    }
}

fn tool_entry(tool: &ToolDef) -> Value {
    let mut entry = json!({
        "name": tool.name,
        "description": tool.description,
        "inputSchema": tool.schema,
        "annotations": if tool.is_read() {
            json!({"readOnlyHint": true, "openWorldHint": false})
        } else {
            json!({"readOnlyHint": false, "destructiveHint": false, "openWorldHint": false})
        },
    });
    if let Some(title) = &tool.title {
        entry["title"] = json!(title);
    }
    if !tool.is_read() {
        let schema = &mut entry["inputSchema"];
        let help = "Optional request_id for exactly-once writes: put a positive safe integer in \
                    tools/call.params._meta[\"chiselkit.dev/requestId\"], not in arguments. \
                    Keep it for retries to the same workbook; use a new ID for each new operation. \
                    Without it, each successful call is a fresh write.";
        schema["description"] = match schema["description"].as_str() {
            Some(authored) => json!(format!("{authored}\n\n{help}")),
            None => json!(help),
        };
    }
    entry
}

#[cfg(test)]
mod tests;
#[cfg(test)]
mod tests_exact;
