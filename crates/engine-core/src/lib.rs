//! Typed, agent-facing workbook API over the `engine-base` fork of IronCalc.
//!
//! M1 is a thin wrapper: inputs go to IronCalc and `evaluate` runs IronCalc's
//! own full evaluation. M2 adds atomic batches (`apply_batch`): the edits are
//! submitted to IronCalc in order, IronCalc's unmodified `Model::evaluate()`
//! recalculates the whole workbook, and the diff is derived by comparing
//! every cell's typed value before and after the batch.

pub mod capability;
#[cfg(test)]
mod coverage;
mod inc;
mod integrity;
mod journal;
mod lineage;
mod nesting;
mod probe;
mod recalc;
mod semantic;
#[cfg(feature = "workbook_sessions")]
pub mod session;
mod snapshot;
#[cfg(feature = "workbook_sessions")]
pub mod structure;
#[cfg(feature = "workbook_sessions")]
mod display;

use std::collections::{BTreeMap, BTreeSet};
use std::sync::{Arc, Mutex, OnceLock};

use engine_base::{
    cell::CellValue as RawValue,
    host_entropy, mock_time,
    types::{ArrayKind, Cell, CellType},
    DefinedNameEntry, Model,
};
use serde::ser::{SerializeStruct, Serializer};
use serde::Serialize;

pub use inc::{Incremental, Work};
pub use journal::{formula_hash, CellChange, Edit, MutationDiff, RowDelta};
#[cfg(feature = "exact_tokens")]
pub use semantic::count_tokens;

use lineage::{FxMap, Graph, Values};

/// The engine release id: committed values can change only with it.
pub const RELEASE: &str = concat!("chiselkit-sheet-", env!("CARGO_PKG_VERSION"));

const WORKBOOK_NAME: &str = "Book1";
const LOCALE: &str = "en";
const LANGUAGE: &str = "en";
const TIMEZONE: &str = "UTC";
const LAST_ROW: i32 = 1_048_576;
const LAST_COLUMN: i32 = 16_384;

/// Whether this build installs a capability tier, and with it the M5
/// semantics. The build with no tier replays the M1-M3 contracts.
const M5: bool = cfg!(feature = "tier0_calc");

/// A cell by `(sheet index, row, column)`.
type Key = (u32, i32, i32);

/// A cell by `(stable sheet ID, row, column)`, rows and columns one-based.
pub type Addr = (u32, i32, i32);

/// One address of a lineage proof.
#[derive(Debug, Clone, PartialEq)]
pub struct LineageNode {
    pub cell: Addr,
    pub value: CellValue,
    /// The verbatim authored input of a stored formula; `None` otherwise.
    pub formula: Option<Arc<str>>,
    /// Direct resolved reads, ascending by address, without duplicates.
    pub reads: Reads,
    /// The latest committed batch that set this non-formula, non-spill address.
    pub last_tx: Option<u64>,
}

/// The direct reads of a proof node, in shared immutable storage. A node
/// without reads holds no storage at all.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Reads(Option<Arc<[Addr]>>);

impl From<Vec<Addr>> for Reads {
    fn from(reads: Vec<Addr>) -> Self {
        Reads((!reads.is_empty()).then(|| Arc::from(reads)))
    }
}

impl AsRef<[Addr]> for Reads {
    fn as_ref(&self) -> &[Addr] {
        self.0.as_deref().unwrap_or(&[])
    }
}

impl std::ops::Deref for Reads {
    type Target = [Addr];
    fn deref(&self) -> &[Addr] {
        self.as_ref()
    }
}

/// The reflexive transitive closure of `target` over current direct reads,
/// one node per address, ascending by address.
#[derive(Debug, Clone, PartialEq)]
pub struct LineageProof {
    pub target: Addr,
    pub nodes: Vec<LineageNode>,
}

/// The kind of an integrity flag. The order is the lexical order of the names.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize)]
pub enum IntegrityKind {
    CircularReference,
    FormulaOverrideDetected,
    OrphanNumericRow,
}

/// One integrity finding: its kind and the cells, ascending by address.
/// A finding that rests on possible reads alone says so; it serializes a
/// `"certainty":"possible"` member, which exact findings never have.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct IntegrityFlag {
    pub kind: IntegrityKind,
    pub cells: Vec<Addr>,
    pub certainty: Certainty,
}

/// Whether a finding or a read is established or only possible.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Default)]
pub enum Certainty {
    #[default]
    Exact,
    Possible,
}

impl Serialize for IntegrityFlag {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let possible = self.certainty == Certainty::Possible;
        let mut flag = serializer.serialize_struct("IntegrityFlag", 2 + possible as usize)?;
        flag.serialize_field("kind", &self.kind)?;
        flag.serialize_field("cells", &self.cells)?;
        if possible {
            flag.serialize_field("certainty", "possible")?;
        }
        flag.end()
    }
}

/// One address of a qualified lineage proof: its confirmed reads, and the
/// reads that only a selector IronCalc's answers could not settle would make.
#[derive(Debug, Clone, PartialEq)]
pub struct PossibleNode {
    pub cell: Addr,
    pub value: CellValue,
    pub formula: Option<Arc<str>>,
    pub reads: Reads,
    pub possible_reads: Vec<Addr>,
    pub last_tx: Option<u64>,
    /// `Exact` when `reads` are all of this node's reads; `Possible` when
    /// they are a lower bound and `possible_reads` the rest of a superset.
    pub certainty: Certainty,
}

/// The closure of `target` over confirmed and possible reads: an explicitly
/// conservative trace, for formulas whose exact lineage cannot be proved.
#[derive(Debug, Clone, PartialEq)]
pub struct PossibleProof {
    pub target: Addr,
    pub nodes: Vec<PossibleNode>,
}

impl Serialize for PossibleNode {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut node = serializer.serialize_struct("PossibleNode", 7)?;
        node.serialize_field("cell", &self.cell)?;
        node.serialize_field("value", &self.value)?;
        node.serialize_field("formula", &self.formula.as_deref())?;
        node.serialize_field("reads", self.reads.as_ref())?;
        node.serialize_field("possible_reads", &self.possible_reads)?;
        node.serialize_field("last_tx", &self.last_tx)?;
        node.serialize_field(
            "certainty",
            match self.certainty {
                Certainty::Exact => "exact",
                Certainty::Possible => "conservative",
            },
        )?;
        node.end()
    }
}

impl Serialize for PossibleProof {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut proof = serializer.serialize_struct("PossibleProof", 2)?;
        proof.serialize_field("target", &self.target)?;
        proof.serialize_field("nodes", &self.nodes)?;
        proof.end()
    }
}

impl Serialize for LineageNode {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut node = serializer.serialize_struct("LineageNode", 5)?;
        node.serialize_field("cell", &self.cell)?;
        node.serialize_field("value", &self.value)?;
        node.serialize_field("formula", &self.formula.as_deref())?;
        node.serialize_field("reads", self.reads.as_ref())?;
        node.serialize_field("last_tx", &self.last_tx)?;
        node.end()
    }
}

impl Serialize for LineageProof {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut proof = serializer.serialize_struct("LineageProof", 2)?;
        proof.serialize_field("target", &self.target)?;
        proof.serialize_field("nodes", &self.nodes)?;
        proof.end()
    }
}

/// The evaluated value of one cell.
#[derive(Debug, Clone, PartialEq)]
pub enum CellValue {
    Blank,
    Number(f64),
    Text(String),
    Boolean(bool),
    Error(String),
}

impl CellValue {
    /// Typed equality: numbers by their bits.
    fn same(&self, other: &CellValue) -> bool {
        match (self, other) {
            (CellValue::Number(a), CellValue::Number(b)) => a.to_bits() == b.to_bits(),
            (a, b) => a == b,
        }
    }
}

/// A workbook evaluated by IronCalc's own engine.
pub struct Workbook {
    model: Model<'static>,
    /// Stable sheet IDs, by tab index. Sheets are only ever appended.
    ids: Vec<u32>,
    /// The last nonempty input of every authored cell, verbatim.
    inputs: BTreeMap<Key, Arc<str>>,
    tx_id: u64,
    /// The latest committed batch that set each address.
    last_tx: FxMap<Key, u64>,
    /// Literals whose committed preimage was a stored formula, and which
    /// have stayed literals since.
    overrides: BTreeSet<Key>,
    /// The direct-read graph of the current committed state, built by the
    /// first `trace_cell` or `verify_integrity` after a commit.
    lineage: OnceLock<Arc<Graph>>,
    /// The workbook-scoped names of the schema, verbatim and immutable.
    names: Vec<(String, String)>,
    /// The syntactic nesting of every stored formula input (M5), and how
    /// many inputs have each nesting, so the deepest is known.
    nesting: FxMap<Key, u32>,
    nesting_counts: BTreeMap<u32, usize>,
    /// The deepest nesting among the schema's name definitions (M5).
    name_nesting: u32,
    /// The handles of the last successful `describe_model`.
    handles: Mutex<Option<Arc<semantic::Catalogue>>>,
    /// The largest sheet ID this workbook has ever used (M11 `addSheet`).
    #[cfg_attr(not(feature = "workbook_sessions"), allow(dead_code))]
    pub(crate) max_sheet_id: u32,
    /// Whether an M11 entry batch has run: checkpoints then carry the workbook.
    #[cfg_attr(not(feature = "workbook_sessions"), allow(dead_code))]
    pub(crate) m11: bool,
}

/// The cells a partial pass may change, read before the batch (DAV-25): the
/// edited cells, the cone and the areas of the arrays among them, sorted;
/// and whether each edited cell held a dynamic anchor.
struct Plan {
    keys: Vec<Key>,
    before: Vec<(Key, CellValue)>,
    edited: Vec<Key>,
    anchors: Vec<bool>,
}

/// The batch clock and entropy stream, installed on this thread for one
/// batch. Dropping it restores whatever the thread held before, so neither
/// leaks into another workbook or a later operation.
struct HostScope {
    clock_ms: i64,
    entropy: u64,
}

impl HostScope {
    fn install(clock_ms: i64, seed: u64) -> Self {
        let scope = Self {
            clock_ms: mock_time::get_milliseconds_since_epoch(),
            entropy: host_entropy::state(),
        };
        mock_time::set_mock_time(clock_ms);
        host_entropy::reset(seed);
        scope
    }
}

impl Drop for HostScope {
    fn drop(&mut self) {
        mock_time::set_mock_time(self.clock_ms);
        host_entropy::reset(self.entropy);
    }
}

/// Builds an IronCalc model from a workbook that did not come through the
/// write path, such as an imported .xlsx file. In a tier build every formula
/// it holds is admitted first, before IronCalc parses any of them: a
/// formula nested deeper than the limit, or calling a function this build
/// does not install, rejects the whole workbook.
pub fn import_model(workbook: engine_base::types::Workbook) -> Result<Model<'static>, String> {
    if M5 {
        capability::admit_workbook(&workbook)?;
    }
    Model::from_workbook(workbook, LANGUAGE)
}

/// Recalculates a whole IronCalc model, such as one from [`import_model`],
/// with this build's semantics: the M5 cycle and draw rules in a tier build.
pub fn recalculate_model(model: &mut Model<'static>, clock_ms: i64, seed: u64) {
    if M5 {
        let ids = model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.sheet_id)
            .collect();
        let nesting =
            capability::admit_workbook(&model.workbook).unwrap_or(capability::MAX_NESTING * 2);
        let host = recalc::Host {
            clock_ms,
            seed,
            tx: 0,
            ids,
            nesting,
        };
        recalc::recalculate(model, &host);
    } else {
        let _host = HostScope::install(clock_ms, seed);
        model.evaluate();
    }
}

/// Write-time admission of one cell input (M5): nesting and installed tier.
fn admit(input: &str, at: impl Fn() -> String) -> Result<(), String> {
    match capability::formula_text(input) {
        Some(formula) => capability::admit(formula, at),
        None => Ok(()),
    }
}

fn valid_sheet_name(name: &str) -> bool {
    let invalid = ['\\', '/', '*', '?', ':', '[', ']'];
    !name.is_empty() && name.chars().count() <= 31 && !name.contains(&invalid[..])
}

impl Workbook {
    /// Creates an empty workbook with one sheet, `Sheet1`, in English, UTC and
    /// IronCalc's default date system.
    pub fn new() -> Result<Self, String> {
        let model = Model::new_empty(WORKBOOK_NAME, LOCALE, TIMEZONE, LANGUAGE)?;
        Ok(Self::from_model(model))
    }

    fn from_model(model: Model<'static>) -> Self {
        let max_sheet_id = model.workbook.worksheets.iter().map(|w| w.sheet_id).max().unwrap_or(0);
        let ids = model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.sheet_id)
            .collect();
        Self {
            model,
            ids,
            inputs: BTreeMap::new(),
            tx_id: 0,
            last_tx: FxMap::default(),
            overrides: BTreeSet::new(),
            lineage: OnceLock::new(),
            names: Vec::new(),
            handles: Mutex::new(None),
            nesting: FxMap::default(),
            nesting_counts: BTreeMap::new(),
            name_nesting: 0,
            max_sheet_id,
            m11: false,
        }
    }

    /// Creates an empty workbook with the sheet catalog `sheets` (first
    /// `(1, "Sheet1")`) and workbook-scoped defined names `(name, expression)`.
    /// This is setup, not a batch: the first `apply_batch` is still tx 1.
    pub fn with_schema(
        sheets: &[(u32, String)],
        names: &[(String, String)],
    ) -> Result<Self, String> {
        let mut book = Self::new()?;
        match sheets.first() {
            Some((1, name)) if name == "Sheet1" => {}
            _ => return Err("the catalog must start with (1, \"Sheet1\")".into()),
        }
        let ops: Vec<Edit> = sheets[1..]
            .iter()
            .map(|(sheet_id, name)| Edit::AddSheet {
                sheet_id: *sheet_id,
                name: name.clone(),
            })
            .collect();
        book.validate(&ops, 0)?;
        for (i, (sheet_id, name)) in sheets.iter().enumerate().skip(1) {
            book.model.insert_sheet(name, i as u32, Some(*sheet_id))?;
            book.ids.push(*sheet_id);
        }
        if M5 {
            for (name, expression) in names {
                let body = expression.strip_prefix('=').unwrap_or(expression);
                capability::admit(body, || format!("the definition of {name}"))?;
                book.name_nesting = book.name_nesting.max(capability::nesting_of(body));
            }
        }
        for (name, expression) in names {
            book.model
                .new_defined_name(DefinedNameEntry::new(name, expression))?;
        }
        book.names = names.to_vec();
        Ok(book)
    }

    /// The lineage proof of `target` in the current committed workbook.
    /// Never evaluates the workbook: the first query after a commit has
    /// IronCalc evaluate selector probes on a frozen scratch copy.
    ///
    /// The proof is exact. When some node of the closure has reads that
    /// only a selector IronCalc's answers could not settle would make (a
    /// volatile predicate, a lambda, a predicate reading its own cycle),
    /// this declines with an error; [`Workbook::trace_cell_possible`]
    /// returns the explicitly conservative trace.
    pub fn trace_cell(&self, target: Addr) -> Result<LineageProof, String> {
        let key = self.target_key(target)?;
        let graph = self.graph()?;
        match graph.vertex(key) {
            Some(v) => graph.trace(target, v).map_err(|cell| {
                format!(
                    "the lineage of {target:?} is not exact: the reads of {cell:?} are only \
                     possible; use trace_cell_possible"
                )
            }),
            None => Ok(LineageProof {
                target,
                nodes: vec![self.blank_node(target, key)],
            }),
        }
    }

    /// The conservative trace of `target`: the closure over confirmed and
    /// possible reads, each node labelled exact or conservative.
    pub fn trace_cell_possible(&self, target: Addr) -> Result<PossibleProof, String> {
        let key = self.target_key(target)?;
        let graph = self.graph()?;
        let exact = |node: &LineageNode| PossibleNode {
            cell: node.cell,
            value: node.value.clone(),
            formula: node.formula.clone(),
            reads: node.reads.clone(),
            possible_reads: Vec::new(),
            last_tx: node.last_tx,
            certainty: Certainty::Exact,
        };
        let Some(start) = graph.vertex(key) else {
            return Ok(PossibleProof {
                target,
                nodes: vec![exact(&self.blank_node(target, key))],
            });
        };
        let closure = graph.closure(start, true);
        if let Some(v) = closure.vertices.iter().find(|v| graph.wild[**v as usize]) {
            return Err(format!(
                "the lineage of {target:?} has no enumerable bound: a dynamic reference of {:?} \
                 may read any cell",
                graph.nodes[*v as usize].cell
            ));
        }
        let nodes = closure
            .vertices
            .iter()
            .map(|&v| {
                let v = v as usize;
                let mut node = exact(&graph.nodes[v]);
                if graph.approximate[v] {
                    node.certainty = Certainty::Possible;
                    node.possible_reads = graph
                        .possible(v)
                        .iter()
                        .map(|w| graph.nodes[*w as usize].cell)
                        .collect();
                }
                node
            })
            .collect();
        Ok(PossibleProof { target, nodes })
    }

    fn target_key(&self, (sheet_id, row, col): Addr) -> Result<Key, String> {
        let sheet = self.index(sheet_id).ok_or("unknown sheet ID")?;
        if !(1..=LAST_ROW).contains(&row) || !(1..=LAST_COLUMN).contains(&col) {
            return Err(format!("cell ({row}, {col}) is outside the sheet"));
        }
        Ok((sheet, row, col))
    }

    fn blank_node(&self, target: Addr, key: Key) -> LineageNode {
        LineageNode {
            cell: target,
            value: CellValue::Blank,
            formula: None,
            reads: Reads::default(),
            last_tx: self.last_tx.get(&key).copied(),
        }
    }

    /// Formula overrides, orphan numeric rows next to summed ranges and
    /// structural cycles in the current committed workbook, sorted.
    pub fn verify_integrity(&self) -> Result<Vec<IntegrityFlag>, String> {
        let values = self.values()?;
        Ok(integrity::State {
            model: &self.model,
            ids: &self.ids,
            inputs: &self.inputs,
            values: &values,
            overrides: &self.overrides,
        }
        .flags())
    }

    fn graph(&self) -> Result<Arc<Graph>, String> {
        if let Some(graph) = self.lineage.get() {
            return Ok(graph.clone());
        }
        let values = self.values()?;
        let graph = Arc::new(self.build_graph(&values));
        Ok(self.lineage.get_or_init(|| graph).clone())
    }

    fn build_graph(&self, values: &Values) -> Graph {
        Graph::build(lineage::Inputs {
            model: &self.model,
            ids: &self.ids,
            inputs: &self.inputs,
            values,
            last_tx: &self.last_tx,
        })
    }

    /// Appends a sheet named `name`.
    pub fn add_sheet(&mut self, name: &str) -> Result<(), String> {
        self.model.add_sheet(name)?;
        self.lineage = OnceLock::new();
        let id = self
            .model
            .workbook
            .worksheets
            .last()
            .map_or(0, |w| w.sheet_id);
        self.ids.push(id);
        Ok(())
    }

    /// Writes `input` to a cell as user input: a leading `=` makes a formula,
    /// a leading `'` forces text, and the empty string clears the cell.
    pub fn set_user_input(
        &mut self,
        sheet: u32,
        row: i32,
        column: i32,
        input: &str,
    ) -> Result<(), String> {
        if M5 {
            let id = self.ids.get(sheet as usize).copied().unwrap_or(sheet);
            admit(input, || format!("({id}, {row}, {column})"))?;
        }
        self.model
            .set_user_input(sheet, row, column, input.to_string())?;
        self.record_input((sheet, row, column), input);
        self.lineage = OnceLock::new();
        Ok(())
    }

    /// Recalculates every formula in the workbook.
    pub fn evaluate(&mut self) -> Result<(), String> {
        if M5 {
            let host = self.host(
                mock_time::get_milliseconds_since_epoch(),
                host_entropy::state(),
                self.tx_id,
            );
            recalc::recalculate(&mut self.model, &host);
        } else {
            self.model.evaluate();
        }
        self.lineage = OnceLock::new();
        Ok(())
    }

    /// Returns the evaluated value of a cell. Formula errors are values, not `Err`.
    pub fn cell_value(&self, sheet: u32, row: i32, column: i32) -> Result<CellValue, String> {
        let kind = self.model.get_cell_type(sheet, row, column)?;
        let raw = self.model.get_cell_value_by_index(sheet, row, column)?;
        match (kind, raw) {
            (CellType::Number, RawValue::None) => Ok(CellValue::Blank),
            (CellType::Number, RawValue::Number(n)) => Ok(CellValue::Number(n)),
            (CellType::LogicalValue, RawValue::Boolean(b)) => Ok(CellValue::Boolean(b)),
            (CellType::Text, RawValue::String(s)) => Ok(CellValue::Text(s)),
            (CellType::ErrorValue, RawValue::String(code)) => Ok(CellValue::Error(code)),
            (kind, raw) => Err(format!(
                "cell ({sheet}, {row}, {column}) has no evaluated value: {kind:?} {raw:?}"
            )),
        }
    }

    /// `(stable ID, name)` of every sheet, in tab order.
    pub fn sheet_catalog(&self) -> Vec<(u32, String)> {
        self.ids
            .iter()
            .zip(&self.model.workbook.worksheets)
            .map(|(id, w)| (*id, w.name.clone()))
            .collect()
    }

    /// `(stable ID, row, column)` of every authored cell and every cell with
    /// a nonblank value, spill children included. Order is unspecified.
    pub fn cell_addresses(&self) -> Vec<(u32, i32, i32)> {
        let mut cells: BTreeSet<Key> = self.inputs.keys().copied().collect();
        cells.extend(self.occupied());
        cells
            .into_iter()
            .map(|(sheet, row, column)| (self.ids[sheet as usize], row, column))
            .collect()
    }

    /// The last nonempty input written to a cell, verbatim; `None` for a cell
    /// never written or cleared.
    pub fn cell_input(&self, sheet_id: u32, row: i32, col: i32) -> Result<Option<String>, String> {
        let sheet = self.index(sheet_id).ok_or("unknown sheet ID")?;
        if !(1..=LAST_ROW).contains(&row) || !(1..=LAST_COLUMN).contains(&col) {
            return Err(format!("cell ({row}, {col}) is outside the sheet"));
        }
        Ok(self.inputs.get(&(sheet, row, col)).map(|s| s.to_string()))
    }

    /// Applies `ops` in order as one transaction and recalculates the whole
    /// workbook with the host clock (Unix milliseconds) and seed. Either
    /// every operation is committed or, on `Err`, nothing is.
    pub fn apply_batch(
        &mut self,
        ops: Vec<Edit>,
        clock_ms: i64,
        seed: u64,
    ) -> Result<(MutationDiff, RowDelta), String> {
        self.apply_ops(ops, clock_ms, seed, true)
    }

    /// `apply_batch`, recalculated incrementally where that gives what the
    /// full pass gives (DAV-25, see `inc`), with the dependency index `index`
    /// that the caller keeps between writes (built here when `None`). The
    /// diff, the delta and every value are those of `apply_batch`.
    pub fn apply_batch_incremental(
        &mut self,
        ops: Vec<Edit>,
        clock_ms: i64,
        seed: u64,
        index: &mut Option<Incremental>,
    ) -> Result<(MutationDiff, RowDelta, Work), String> {
        self.apply_ops_with::<true>(ops, clock_ms, seed, true, Some(index))
    }

    /// `apply_batch`; without `evaluate` the inputs, provenance and
    /// transaction move but no value is recalculated (and the diff is empty).
    pub(crate) fn apply_ops(
        &mut self,
        ops: Vec<Edit>,
        clock_ms: i64,
        seed: u64,
        evaluate: bool,
    ) -> Result<(MutationDiff, RowDelta), String> {
        self.apply_ops_with::<false>(ops, clock_ms, seed, evaluate, None)
            .map(|(diff, delta, _)| (diff, delta))
    }

    /// The batch, with the incremental path compiled in only when `INC`: the
    /// full path's instance links none of it, so a build whose callers never
    /// ask for it (the tier builds without sessions) does not carry it.
    fn apply_ops_with<const INC: bool>(
        &mut self,
        ops: Vec<Edit>,
        clock_ms: i64,
        seed: u64,
        evaluate: bool,
        index: Option<&mut Option<Incremental>>,
    ) -> Result<(MutationDiff, RowDelta, Work), String> {
        let mut index = if INC { index } else { None };
        self.validate(&ops, seed)?;
        let mut work = Work::default();
        let plan = match index.as_deref_mut() {
            Some(index) if INC && evaluate && M5 => self.plan(&ops, index, &mut work)?,
            _ => None,
        };
        let before = if evaluate && plan.is_none() { self.values()? } else { Values::default() };
        let preimage: Vec<(Key, bool)> = ops
            .iter()
            .filter_map(|op| match op {
                Edit::Set {
                    sheet_id, row, col, ..
                } => self.index(*sheet_id).map(|sheet| {
                    let key = (sheet, *row, *col);
                    (key, self.stores_formula(key))
                }),
                Edit::AddSheet { .. } => None,
            })
            .collect();
        self.lineage = OnceLock::new();
        let _host = HostScope::install(clock_ms, seed);
        let mut written: BTreeSet<Key> = BTreeSet::new();
        for op in &ops {
            match op {
                Edit::AddSheet { sheet_id, name } => {
                    let end = self.ids.len() as u32;
                    self.model.insert_sheet(name, end, Some(*sheet_id))?;
                    self.ids.push(*sheet_id);
                }
                Edit::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } => {
                    let sheet = self.index(*sheet_id).ok_or("unknown sheet ID")?;
                    self.model
                        .set_user_input(sheet, *row, *col, input.clone())?;
                    self.record_input((sheet, *row, *col), input);
                    written.insert((sheet, *row, *col));
                }
            }
        }
        let structural = ops.iter().any(|op| !matches!(op, Edit::Set { .. }));
        if let Some(index) = index.as_deref_mut().filter(|_| INC) {
            match index {
                Some(_) if structural => *index = None,
                Some(index) => {
                    let keys: Vec<Key> = written.iter().copied().collect();
                    index.update(&self.model, &keys);
                }
                None => {}
            }
        }
        let mut before = before;
        let mut after = None;
        if !evaluate {
        } else if let Some(plan) = plan {
            match self.run_plan(&plan, clock_ms, seed, &mut work)? {
                Some(values) => {
                    work.incremental = true;
                    work.cells_read = Some(plan.keys.len() + values.len());
                    before = plan.before.into_iter().filter(|(_, v)| *v != CellValue::Blank).collect();
                    after = Some(values.into_iter().filter(|(_, v)| *v != CellValue::Blank).collect());
                }
                None => {
                    // The partial pass left every cell outside the plan as it
                    // was before the batch, and the plan's as they were kept.
                    let mut was = Values::default();
                    for key in self.occupied() {
                        if plan.keys.binary_search(&key).is_err() {
                            let value = self.cell_value(key.0, key.1, key.2)?;
                            if value != CellValue::Blank {
                                was.insert(key, value);
                            }
                        }
                    }
                    was.extend(plan.before.into_iter().filter(|(_, v)| *v != CellValue::Blank));
                    before = was;
                    self.full_pass(clock_ms, seed, &mut work);
                    self.refresh_index(index.as_deref_mut());
                }
            }
        } else if M5 {
            self.full_pass(clock_ms, seed, &mut work);
            if INC {
                self.refresh_index(index.as_deref_mut());
            }
        } else {
            self.model.evaluate();
        }
        if let Some(index) = index {
            work.index_entries = index.as_ref().map_or(0, Incremental::entries);
        }
        let after = match after {
            Some(after) => after,
            None if evaluate => self.values()?,
            None => Values::default(),
        };
        self.tx_id += 1;
        for key in &written {
            self.last_tx.insert(*key, self.tx_id);
        }
        let (model, inputs) = (&self.model, &self.inputs);
        self.overrides
            .retain(|key| integrity::is_literal(model, inputs, *key));
        for (key, was_formula) in preimage {
            if was_formula && integrity::is_literal(model, inputs, key) {
                self.overrides.insert(key);
            }
        }
        let diff = self.diff(before, after, &written);
        let delta = RowDelta {
            tx_id: self.tx_id,
            clock_ms,
            seed,
            ops,
        };
        Ok((diff, delta, work))
    }

    /// The M5 full pass of a batch.
    fn full_pass(&mut self, clock_ms: i64, seed: u64, work: &mut Work) {
        let host = self.host(clock_ms, seed, self.tx_id + 1);
        recalc::recalculate(&mut self.model, &host);
        work.full = true;
    }

    /// After a full pass, the index learns what the pass left (or is built,
    /// if there is none and the batch kept one).
    fn refresh_index(&self, index: Option<&mut Option<Incremental>>) {
        if let Some(index) = index {
            match index {
                Some(index) => index.blocked = inc::blocked(&self.model),
                None => *index = Some(Incremental::build(&self.model)),
            }
        }
    }

    /// Decides, before `ops` are written, whether the incremental path may
    /// compute them, and if so reads the plan's cells as they are. Returns
    /// `None` with `work.fallback` set when the full pass must.
    fn plan(&mut self, ops: &[Edit], index: &mut Option<Incremental>, work: &mut Work) -> Result<Option<Plan>, String> {
        let reason = 'decide: {
            if ops.iter().any(|op| !matches!(op, Edit::Set { .. })) {
                break 'decide "structural";
            }
            if index.is_none() {
                if !self.model.evaluated() {
                    break 'decide "not-evaluated";
                }
                *index = Some(Incremental::build(&self.model));
            }
            let Some(index) = index.as_mut() else {
                break 'decide "not-evaluated";
            };
            if self.model.last_pass_circular() {
                break 'decide "cycle-before";
            }
            if index.blocked {
                break 'decide "blocked-anchor";
            }
            let mut edited: Vec<Key> = ops
                .iter()
                .filter_map(|op| match op {
                    Edit::Set { sheet_id, row, col, .. } => self.index(*sheet_id).map(|s| (s, *row, *col)),
                    Edit::AddSheet { .. } => None,
                })
                .collect();
            edited.sort_unstable();
            edited.dedup();
            let in_array = edited.iter().any(|&(s, r, c)| {
                match self.model.workbook.worksheets[s as usize].cell(r, c).as_deref() {
                    Some(Cell::SpillCell { .. }) => true,
                    Some(Cell::ArrayFormula { kind, r, .. }) => !matches!(kind, ArrayKind::Dynamic) || *r != (1, 1),
                    _ => false,
                }
            });
            if in_array {
                break 'decide "edits-array";
            }
            let Some(cone) = index.cone(&self.model, &edited, index.formulas() / 2) else {
                break 'decide "large";
            };
            let mut keys = edited.clone();
            for key in cone.iter().chain(&edited) {
                if let Some((width, height)) = inc::array_area(&self.model, *key) {
                    for row in key.1..key.1 + height {
                        for col in key.2..key.2 + width {
                            keys.push((key.0, row, col));
                        }
                    }
                }
            }
            keys.extend(cone);
            keys.sort_unstable();
            keys.dedup();
            let before = keys
                .iter()
                .map(|k| Ok((*k, self.cell_value(k.0, k.1, k.2)?)))
                .collect::<Result<Vec<_>, String>>()?;
            let anchors = edited.iter().map(|k| self.dynamic_anchor(*k)).collect();
            return Ok(Some(Plan { keys, before, edited, anchors }));
        };
        work.fallback = Some(reason);
        Ok(None)
    }

    /// Runs a plan's partial pass after the batch is written. Returns the
    /// values of the plan's cells after it, or `None` with `work.fallback`
    /// set when the full pass must compute the batch instead.
    fn run_plan(&mut self, plan: &Plan, clock_ms: i64, seed: u64, work: &mut Work) -> Result<Option<Vec<(Key, CellValue)>>, String> {
        let anchors_moved = plan
            .edited
            .iter()
            .zip(&plan.anchors)
            .any(|(k, was)| self.dynamic_anchor(*k) != *was);
        if anchors_moved {
            work.fallback = Some("anchor-set");
            return Ok(None);
        }
        let roots: Vec<_> = plan
            .keys
            .iter()
            .filter(|&&(s, r, c)| {
                self.model.workbook.worksheets[s as usize]
                    .cell(r, c)
                    .is_some_and(|cell| cell.get_formula().is_some())
            })
            .map(|k| inc::cell_ref(*k))
            .collect();
        work.partial = roots.len();
        let host = self.host(clock_ms, seed, self.tx_id + 1);
        if let Err(fallback) = recalc::recalculate_partial(&mut self.model, &host, &roots) {
            work.fallback = Some(fallback);
            return Ok(None);
        }
        plan.keys
            .iter()
            .map(|k| Ok((*k, self.cell_value(k.0, k.1, k.2)?)))
            .collect::<Result<Vec<_>, String>>()
            .map(Some)
    }

    /// Whether a dynamic array formula is stored at `key`.
    fn dynamic_anchor(&self, (sheet, row, col): Key) -> bool {
        matches!(
            self.model.workbook.worksheets[sheet as usize].cell(row, col).as_deref(),
            Some(Cell::ArrayFormula { kind: ArrayKind::Dynamic, .. })
        )
    }

    /// Whether IronCalc stored the cell as a formula, rather than as a value.
    fn stores_formula(&self, (sheet, row, column): Key) -> bool {
        self.model
            .workbook
            .worksheet(sheet)
            .ok()
            .and_then(|w| w.cell(row, column))
            .is_some_and(|cell| cell.has_formula())
    }

    fn index(&self, sheet_id: u32) -> Option<u32> {
        self.ids
            .iter()
            .position(|id| *id == sheet_id)
            .map(|i| i as u32)
    }

    fn record_input(&mut self, key: Key, input: &str) {
        if input.is_empty() {
            self.inputs.remove(&key);
        } else {
            self.inputs.insert(key, Arc::from(input));
        }
        if M5 {
            if let Some(old) = self.nesting.remove(&key) {
                if let Some(n) = self.nesting_counts.get_mut(&old) {
                    *n -= 1;
                    if *n == 0 {
                        self.nesting_counts.remove(&old);
                    }
                }
            }
            if let Some(formula) = capability::formula_text(input) {
                let depth = capability::nesting_of(formula);
                self.nesting.insert(key, depth);
                *self.nesting_counts.entry(depth).or_default() += 1;
            }
        }
    }

    /// The host inputs of an M5 recalculation for transaction `tx`.
    fn host(&self, clock_ms: i64, seed: u64, tx: u64) -> recalc::Host {
        let deepest = self.nesting_counts.keys().next_back().copied().unwrap_or(0);
        recalc::Host {
            clock_ms,
            seed,
            tx,
            ids: self.ids.clone(),
            nesting: deepest + self.name_nesting,
        }
    }

    /// Rejects a batch that IronCalc would refuse part of.
    fn validate(&self, ops: &[Edit], seed: u64) -> Result<(), String> {
        if seed > i64::MAX as u64 {
            return Err("seed outside 0..=i64::MAX".into());
        }
        let mut ids = self.ids.clone();
        let mut names: Vec<String> = self
            .model
            .workbook
            .worksheets
            .iter()
            .map(|w| w.name.to_uppercase())
            .collect();
        for op in ops {
            match op {
                Edit::AddSheet { sheet_id, name } => {
                    if *sheet_id == 0 || ids.contains(sheet_id) {
                        return Err(format!("sheet ID {sheet_id} is zero or taken"));
                    }
                    if !valid_sheet_name(name) || names.contains(&name.to_uppercase()) {
                        return Err(format!("invalid or duplicate sheet name '{name}'"));
                    }
                    ids.push(*sheet_id);
                    names.push(name.to_uppercase());
                }
                Edit::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                } => {
                    if !ids.contains(sheet_id) {
                        return Err(format!("unknown sheet ID {sheet_id}"));
                    }
                    if !(1..=LAST_ROW).contains(row) || !(1..=LAST_COLUMN).contains(col) {
                        return Err(format!("cell ({row}, {col}) is outside the sheet"));
                    }
                    if M5 {
                        admit(input, || format!("({sheet_id}, {row}, {col})"))?;
                    }
                }
            }
        }
        Ok(())
    }

    /// Every cell IronCalc stores, on every sheet.
    fn occupied(&self) -> impl Iterator<Item = Key> + '_ {
        self.model
            .workbook
            .worksheets
            .iter()
            .enumerate()
            .flat_map(|(sheet, ws)| {
                ws.sheet_data
                    .cells()
                    .map(move |(row, column, _)| (sheet as u32, row, column))
            })
    }

    /// The typed value of every nonblank cell.
    fn values(&self) -> Result<Values, String> {
        let mut values = Values::default();
        for key in self.occupied() {
            let value = self.cell_value(key.0, key.1, key.2)?;
            if value != CellValue::Blank {
                values.insert(key, value);
            }
        }
        Ok(values)
    }

    /// The written cells, each from its value before the batch to its value
    /// after, and every other cell whose typed value moved, each sorted by
    /// stable sheet ID, row and column.
    fn diff(&self, mut before: Values, mut after: Values, written: &BTreeSet<Key>) -> MutationDiff {
        let change = |key: Key, before: Option<CellValue>, after: Option<CellValue>| CellChange {
            sheet_id: self.ids[key.0 as usize],
            row: key.1,
            col: key.2,
            before: before.unwrap_or(CellValue::Blank),
            after: after.unwrap_or(CellValue::Blank),
            formula_hash: self
                .inputs
                .get(&key)
                .filter(|input| input.starts_with('=') && self.stores_formula(key))
                .map(|input| formula_hash(input)),
        };
        let mut changed_inputs: Vec<CellChange> = written
            .iter()
            .map(|key| change(*key, before.remove(key), after.remove(key)))
            .collect();
        let mut moved: BTreeSet<Key> = BTreeSet::new();
        for (key, value) in &before {
            if !after.get(key).is_some_and(|a| a.same(value)) {
                moved.insert(*key);
            }
        }
        for key in after.keys() {
            if !before.contains_key(key) {
                moved.insert(*key);
            }
        }
        let mut recomputed_dependents: Vec<CellChange> = moved
            .into_iter()
            .map(|key| change(key, before.remove(&key), after.remove(&key)))
            .collect();
        let order = |c: &CellChange| (c.sheet_id, c.row, c.col);
        changed_inputs.sort_by_key(order);
        recomputed_dependents.sort_by_key(order);
        MutationDiff {
            tx_id: self.tx_id,
            changed_inputs,
            recomputed_dependents,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn value(wb: &Workbook, sheet: u32, row: i32, column: i32) -> CellValue {
        wb.cell_value(sheet, row, column).unwrap()
    }

    #[test]
    fn new_workbook_has_one_blank_sheet() {
        let wb = Workbook::new().unwrap();
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Blank);
        assert!(wb.cell_value(1, 1, 1).is_err());
    }

    #[test]
    fn typed_values() {
        let mut wb = Workbook::new().unwrap();
        wb.set_user_input(0, 1, 1, "2").unwrap();
        wb.set_user_input(0, 1, 2, "=A1*3").unwrap();
        wb.set_user_input(0, 1, 3, "hello").unwrap();
        wb.set_user_input(0, 1, 4, "TRUE").unwrap();
        wb.set_user_input(0, 1, 5, "=1/0").unwrap();
        wb.set_user_input(0, 1, 6, "'#DIV/0!").unwrap();
        wb.set_user_input(0, 1, 7, "'=A1").unwrap();
        wb.set_user_input(0, 1, 8, "=\"\"").unwrap();
        wb.set_user_input(0, 1, 9, "0").unwrap();
        wb.evaluate().unwrap();
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Number(2.0));
        assert_eq!(value(&wb, 0, 1, 2), CellValue::Number(6.0));
        assert_eq!(value(&wb, 0, 1, 3), CellValue::Text("hello".into()));
        assert_eq!(value(&wb, 0, 1, 4), CellValue::Boolean(true));
        assert_eq!(value(&wb, 0, 1, 5), CellValue::Error("#DIV/0!".into()));
        assert_eq!(value(&wb, 0, 1, 6), CellValue::Text("#DIV/0!".into()));
        assert_eq!(value(&wb, 0, 1, 7), CellValue::Text("=A1".into()));
        assert_eq!(value(&wb, 0, 1, 8), CellValue::Text(String::new()));
        assert_eq!(value(&wb, 0, 1, 9), CellValue::Number(0.0));
    }

    #[test]
    fn clear_cross_sheet_cycles_and_spills() {
        let mut wb = Workbook::new().unwrap();
        wb.add_sheet("Data").unwrap();
        wb.set_user_input(1, 1, 1, "5").unwrap();
        wb.set_user_input(0, 1, 1, "=Data!A1+1").unwrap();
        wb.set_user_input(0, 2, 1, "=A3").unwrap();
        wb.set_user_input(0, 3, 1, "=A2").unwrap();
        wb.set_user_input(0, 1, 3, "=SEQUENCE(3)").unwrap();
        wb.evaluate().unwrap();
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Number(6.0));
        assert_eq!(value(&wb, 0, 2, 1), CellValue::Error("#CIRC!".into()));
        assert_eq!(value(&wb, 0, 3, 3), CellValue::Number(3.0));

        wb.set_user_input(1, 1, 1, "").unwrap();
        wb.set_user_input(0, 3, 1, "7").unwrap();
        wb.set_user_input(0, 1, 3, "=SEQUENCE(2)").unwrap();
        wb.evaluate().unwrap();
        assert_eq!(value(&wb, 1, 1, 1), CellValue::Blank);
        assert_eq!(value(&wb, 0, 1, 1), CellValue::Number(1.0));
        assert_eq!(value(&wb, 0, 2, 1), CellValue::Number(7.0));
        assert_eq!(value(&wb, 0, 2, 3), CellValue::Number(2.0));
        assert_eq!(value(&wb, 0, 3, 3), CellValue::Blank);
    }
}

#[cfg(test)]
mod batch_tests {
    use super::*;

    fn set(sheet_id: u32, row: i32, col: i32, input: &str) -> Edit {
        Edit::Set {
            sheet_id,
            row,
            col,
            input: input.to_string(),
        }
    }

    fn add_sheet(sheet_id: u32, name: &str) -> Edit {
        Edit::AddSheet {
            sheet_id,
            name: name.to_string(),
        }
    }

    fn apply(wb: &mut Workbook, ops: Vec<Edit>) -> MutationDiff {
        wb.apply_batch(ops, 0, 0).unwrap().0
    }

    fn cells(changes: &[CellChange]) -> Vec<(u32, i32, i32)> {
        changes.iter().map(|c| (c.sheet_id, c.row, c.col)).collect()
    }

    #[test]
    fn canonical_json_matches_the_contract_example() {
        let mut wb = Workbook::new().unwrap();
        apply(&mut wb, vec![set(1, 1, 1, "2"), set(1, 1, 2, "=A1+1")]);
        let diff = apply(&mut wb, vec![set(1, 1, 1, "3")]);
        assert_eq!(
            serde_json::to_string(&diff).unwrap(),
            r#"{"tx_id":2,"changed_inputs":[{"sheet_id":1,"row":1,"col":1,"before":["number","4000000000000000"],"after":["number","4008000000000000"],"formula_hash":null}],"recomputed_dependents":[{"sheet_id":1,"row":1,"col":2,"before":["number","4008000000000000"],"after":["number","4010000000000000"],"formula_hash":"78963ea477c45e2a"}]}"#
        );
    }

    #[test]
    fn every_success_consumes_a_tx_and_rejects_consume_nothing() {
        let mut wb = Workbook::new().unwrap();
        let diff = apply(&mut wb, vec![]);
        assert_eq!(diff.tx_id, 1);
        assert!(diff.changed_inputs.is_empty() && diff.recomputed_dependents.is_empty());
        let bad = vec![add_sheet(9, "Data"), set(9, 1, 1, "5"), set(4, 1, 1, "1")];
        assert!(wb.apply_batch(bad, 0, 0).is_err());
        assert!(wb.apply_batch(vec![set(1, 1, 1, "1")], 0, 1 << 63).is_err());
        assert_eq!(wb.sheet_catalog(), vec![(1, "Sheet1".to_string())]);
        assert!(wb.cell_addresses().is_empty());
        let diff = apply(&mut wb, vec![set(1, 1, 1, "4"), set(1, 1, 1, "4")]);
        assert_eq!(diff.tx_id, 2);
        assert_eq!(cells(&diff.changed_inputs), vec![(1, 1, 1)]);
        let diff = apply(&mut wb, vec![set(1, 1, 1, "4")]);
        assert_eq!(cells(&diff.changed_inputs), vec![(1, 1, 1)]);
        assert!(diff.recomputed_dependents.is_empty());
    }

    #[test]
    fn changes_are_sorted_by_stable_id_not_tab_order() {
        let mut wb = Workbook::new().unwrap();
        let diff = apply(
            &mut wb,
            vec![
                add_sheet(700, "Late"),
                add_sheet(5, "Early"),
                set(700, 2, 1, "=Early!A1*2"),
                set(5, 1, 1, "=Sheet1!B1+1"),
                set(1, 1, 2, "1"),
            ],
        );
        assert_eq!(
            cells(&diff.changed_inputs),
            vec![(1, 1, 2), (5, 1, 1), (700, 2, 1)]
        );
        let diff = apply(&mut wb, vec![set(1, 1, 2, "2")]);
        assert_eq!(
            cells(&diff.recomputed_dependents),
            vec![(5, 1, 1), (700, 2, 1)]
        );
        assert_eq!(diff.recomputed_dependents[1].after, CellValue::Number(6.0));
    }

    #[test]
    fn vanished_spill_children_and_cleared_cells_are_reported() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![set(1, 1, 1, "3"), set(1, 1, 2, "=SEQUENCE(A1)")],
        );
        assert_eq!(wb.cell_addresses().len(), 4);
        let diff = apply(&mut wb, vec![set(1, 1, 1, "1")]);
        assert_eq!(
            cells(&diff.recomputed_dependents),
            vec![(1, 2, 2), (1, 3, 2)]
        );
        assert!(diff
            .recomputed_dependents
            .iter()
            .all(|c| c.after == CellValue::Blank && c.formula_hash.is_none()));
        let diff = apply(&mut wb, vec![set(1, 1, 2, "")]);
        assert_eq!(diff.changed_inputs[0].after, CellValue::Blank);
        assert_eq!(diff.changed_inputs[0].formula_hash, None);
        assert_eq!(wb.cell_input(1, 1, 2).unwrap(), None);
    }

    #[cfg(not(feature = "tier0_calc"))]
    #[test]
    fn rand_draws_from_the_batch_seed_in_order() {
        let mut wb = Workbook::new().unwrap();
        wb.apply_batch(vec![set(1, 1, 1, "=RAND()")], 0, 0).unwrap();
        assert_eq!(
            wb.cell_value(0, 1, 1).unwrap(),
            CellValue::Number(f64::from_bits(0x3fec_4415_072f_63b9))
        );
        let (diff, _) = wb.apply_batch(vec![], 0, 0).unwrap();
        assert!(diff.recomputed_dependents.is_empty());
        let (diff, _) = wb.apply_batch(vec![], 0, 1).unwrap();
        assert_eq!(cells(&diff.recomputed_dependents), vec![(1, 1, 1)]);
    }

    #[cfg(feature = "tier3_full")]
    #[test]
    fn draws_are_keyed_by_transaction_sheet_and_cell() {
        use engine_base::host_entropy::keyed_draw;
        let mut wb = Workbook::new().unwrap();
        wb.apply_batch(vec![add_sheet(3_700_400_123, "East")], 0, 0)
            .unwrap();
        let seed = 0x6FED_CBA9_8765_4321;
        wb.apply_batch(
            vec![
                set(1, 1, 1, "=RAND()+RAND()"),
                set(3_700_400_123, 1, 2, "=RAND()"),
                set(1, 2, 1, "=IF(FALSE,RAND(),0)+RAND()"),
            ],
            0,
            seed,
        )
        .unwrap();
        let draw = |cell, k| keyed_draw(seed, 2, cell, k);
        assert_eq!(
            wb.cell_value(1, 1, 2).unwrap(),
            CellValue::Number(f64::from_bits(0x3fd6_2dca_5115_433e))
        );
        assert_eq!(
            wb.cell_value(0, 1, 1).unwrap(),
            CellValue::Number(draw((1, 1, 1), 1) + draw((1, 1, 1), 2))
        );
        assert_eq!(
            wb.cell_value(0, 2, 1).unwrap(),
            CellValue::Number(0.0 + draw((1, 2, 1), 1))
        );
    }

    #[cfg(feature = "tier3_full")]
    #[test]
    fn long_rand_chains_draw_once_per_cell() {
        use engine_base::host_entropy::keyed_draw;
        let mut wb = Workbook::new().unwrap();
        let n = 120;
        let mut ops: Vec<Edit> = (1..n)
            .map(|r| set(1, r, 1, &format!("=RAND()+A{}", r + 1)))
            .collect();
        ops.push(set(1, n, 1, "=RAND()"));
        wb.apply_batch(ops, 0, 5).unwrap();
        let mut sum = keyed_draw(5, 1, (1, n, 1), 1);
        for r in (1..n).rev() {
            sum = keyed_draw(5, 1, (1, r, 1), 1) + sum;
        }
        assert_eq!(wb.cell_value(0, 1, 1).unwrap(), CellValue::Number(sum));
    }

    #[test]
    fn now_reads_the_batch_clock() {
        let mut wb = Workbook::new().unwrap();
        wb.apply_batch(vec![set(1, 1, 1, "=NOW()")], 86_400_000, 0)
            .unwrap();
        let day = wb.cell_value(0, 1, 1).unwrap();
        wb.apply_batch(vec![], 2 * 86_400_000, 0).unwrap();
        match (day, wb.cell_value(0, 1, 1).unwrap()) {
            (CellValue::Number(a), CellValue::Number(b)) => assert_eq!(b - a, 1.0),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn host_clock_and_entropy_stay_inside_the_batch() {
        let clock = mock_time::get_milliseconds_since_epoch();
        host_entropy::reset(7);
        let mut wb = Workbook::new().unwrap();
        wb.apply_batch(vec![set(1, 1, 1, "=RAND()")], i64::MAX, 0)
            .unwrap();
        assert_eq!(mock_time::get_milliseconds_since_epoch(), clock);
        assert_eq!(host_entropy::state(), 7);
        let mut other = Workbook::new().unwrap();
        let (diff, delta) = other.apply_batch(vec![], 0, 0).unwrap();
        assert_eq!(delta.tx_id, 1);
        assert!(diff.changed_inputs.is_empty() && diff.recomputed_dependents.is_empty());
    }

    #[test]
    fn only_stored_eq_formulas_have_a_hash() {
        let mut wb = Workbook::new().unwrap();
        let inputs = [
            "=", "'=A1", " =1", "+A1", "-A1", "+1", "-1", "=\"=\"", "= 1",
        ];
        let ops = (1..)
            .zip(inputs)
            .map(|(row, input)| set(1, row, 1, input))
            .collect();
        let diff = apply(&mut wb, ops);
        let hashes: Vec<Option<String>> = diff
            .changed_inputs
            .iter()
            .map(|c| c.formula_hash.clone())
            .collect();
        let mut expected = vec![None; 7];
        expected.push(Some(formula_hash("=\"=\"")));
        expected.push(Some(formula_hash("= 1")));
        assert_eq!(hashes, expected);
        assert_eq!(value_of(&wb, 1), CellValue::Text("=".into()));
        assert_eq!(value_of(&wb, 8), CellValue::Text("=".into()));
    }

    fn value_of(wb: &Workbook, row: i32) -> CellValue {
        wb.cell_value(0, row, 1).unwrap()
    }

    #[test]
    fn cycles_are_values() {
        let mut wb = Workbook::new().unwrap();
        let diff = apply(&mut wb, vec![set(1, 1, 1, "=B1"), set(1, 1, 2, "=A1")]);
        assert_eq!(
            diff.changed_inputs[0].after,
            CellValue::Error("#CIRC!".into())
        );
    }

    fn proof_json(wb: &Workbook, target: Addr) -> String {
        serde_json::to_string(&wb.trace_cell(target).unwrap()).unwrap()
    }

    fn reads_of(wb: &Workbook, target: Addr, cell: Addr) -> Vec<Addr> {
        let proof = wb.trace_cell(target).unwrap();
        let node = proof.nodes.iter().find(|n| n.cell == cell).unwrap();
        node.reads.as_ref().to_vec()
    }

    fn flags_json(wb: &Workbook) -> String {
        serde_json::to_string(&wb.verify_integrity().unwrap()).unwrap()
    }

    #[test]
    fn proof_matches_the_contract_example() {
        let mut wb = Workbook::new().unwrap();
        apply(&mut wb, vec![set(1, 1, 1, "2"), set(1, 1, 2, "=A1+A1")]);
        assert_eq!(
            proof_json(&wb, (1, 1, 2)),
            r#"{"target":[1,1,2],"nodes":[{"cell":[1,1,1],"value":["number","4000000000000000"],"formula":null,"reads":[],"last_tx":1},{"cell":[1,1,2],"value":["number","4010000000000000"],"formula":"=A1+A1","reads":[[1,1,1]],"last_tx":null}]}"#
        );
        apply(&mut wb, vec![set(1, 1, 2, "+A1")]);
        let proof = wb.trace_cell((1, 1, 2)).unwrap();
        assert_eq!(proof.nodes[1].formula.as_deref(), Some("+A1"));
        for invalid in [(0, 1, 1), (1, 0, 1), (1, 1_048_577, 1), (1, 1, 16_385)] {
            assert!(wb.trace_cell(invalid).is_err());
        }
    }

    #[test]
    fn reads_follow_selected_arms_and_dynamic_targets() {
        let mut wb = Workbook::with_schema(
            &[(1, "Sheet1".into()), (47, "Rate Table".into())],
            &[("Rate".into(), "'Rate Table'!$A$2".into())],
        )
        .unwrap();
        apply(
            &mut wb,
            vec![
                set(47, 2, 1, "5"),
                set(1, 1, 1, "TRUE"),
                set(1, 1, 2, "=IF(A1,Rate,C1)"),
                set(1, 2, 1, "=\"'Rate Table'!A\"&2"),
                set(1, 2, 2, "=INDIRECT(A2)"),
                set(1, 3, 1, "1"),
                set(1, 3, 2, "=SUM(OFFSET(D1,A3,0,2,1))"),
                set(1, 4, 2, "=IF(1/0,C1,C2)"),
                set(1, 5, 2, "=INDIRECT(\"Missing!A1\")"),
            ],
        );
        assert_eq!(reads_of(&wb, (1, 1, 2), (1, 1, 2)), [(1, 1, 1), (47, 2, 1)]);
        assert_eq!(reads_of(&wb, (1, 2, 2), (1, 2, 2)), [(1, 2, 1), (47, 2, 1)]);
        assert_eq!(
            reads_of(&wb, (1, 3, 2), (1, 3, 2)),
            [(1, 2, 4), (1, 3, 1), (1, 3, 4)]
        );
        assert_eq!(reads_of(&wb, (1, 4, 2), (1, 4, 2)), []);
        assert_eq!(reads_of(&wb, (1, 5, 2), (1, 5, 2)), []);
        apply(&mut wb, vec![set(1, 1, 1, "FALSE")]);
        assert_eq!(reads_of(&wb, (1, 1, 2), (1, 1, 2)), [(1, 1, 1), (1, 1, 3)]);
        let proof = wb.trace_cell((1, 1, 2)).unwrap();
        let blank = proof.nodes.iter().find(|n| n.cell == (1, 1, 3)).unwrap();
        assert_eq!(
            (blank.value.clone(), blank.last_tx),
            (CellValue::Blank, None)
        );
    }

    #[test]
    fn range_operator_spans_a_multi_cell_offset_endpoint() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "1"),
                set(1, 1, 3, "=SUM(B2:OFFSET(B2,0,0,2,2))"),
                set(1, 1, 4, "=SUM(B2:OFFSET(D5:D6,0,A1))"),
            ],
        );
        assert_eq!(
            reads_of(&wb, (1, 1, 3), (1, 1, 3)),
            [(1, 2, 2), (1, 2, 3), (1, 3, 2), (1, 3, 3)]
        );
        let wide: Vec<_> = (2..=6)
            .flat_map(|r| (2..=5).map(move |c| (1, r, c)))
            .chain([(1, 1, 1)])
            .collect::<std::collections::BTreeSet<_>>()
            .into_iter()
            .collect();
        assert_eq!(reads_of(&wb, (1, 1, 4), (1, 1, 4)), wide);
    }

    #[test]
    fn diamonds_share_nodes_and_cycles_stop() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "1"),
                set(1, 1, 2, "=A1"),
                set(1, 1, 3, "=A1"),
                set(1, 1, 4, "=B1+C1"),
                set(1, 2, 1, "=B2"),
                set(1, 2, 2, "=A2"),
            ],
        );
        let cells: Vec<Addr> = wb
            .trace_cell((1, 1, 4))
            .unwrap()
            .nodes
            .iter()
            .map(|n| n.cell)
            .collect();
        assert_eq!(cells, [(1, 1, 1), (1, 1, 2), (1, 1, 3), (1, 1, 4)]);
        assert_eq!(wb.trace_cell((1, 2, 1)).unwrap().nodes.len(), 2);
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"CircularReference","cells":[[1,2,1],[1,2,2]]}]"#
        );
    }

    #[test]
    fn spill_children_read_their_anchor() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "3"),
                set(1, 1, 2, "=SEQUENCE(A1)"),
                set(1, 1, 4, "=B3+1"),
            ],
        );
        let proof = wb.trace_cell((1, 1, 4)).unwrap();
        let child = proof.nodes.iter().find(|n| n.cell == (1, 3, 2)).unwrap();
        assert_eq!((child.formula.clone(), child.last_tx), (None, None));
        assert_eq!(child.reads.as_ref(), [(1, 1, 2)]);
        apply(&mut wb, vec![set(1, 1, 1, "1")]);
        assert_eq!(reads_of(&wb, (1, 1, 4), (1, 3, 2)), []);
    }

    #[test]
    fn structural_cycles_ignore_circ_values() {
        let mut wb = Workbook::new().unwrap();
        apply(&mut wb, vec![set(1, 1, 1, "=#CIRC!"), set(1, 1, 2, "=A1")]);
        assert_eq!(flags_json(&wb), "[]");
        apply(&mut wb, vec![set(1, 3, 3, "=OFFSET(C3,0,0)")]);
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"CircularReference","cells":[[1,3,3]]}]"#
        );
    }

    #[test]
    fn templates_compare_range_endpoints_as_authored() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 5, 1, "=SUM(C1:$C3)"),
                set(1, 5, 2, "2"),
                set(1, 5, 3, "=SUM(E1:$C3)"),
                set(1, 5, 6, "=SUM(C$3:C1)"),
                set(1, 6, 6, "2"),
                set(1, 7, 6, "=SUM(C$3:C3)"),
                set(1, 10, 8, "=SUM(J20:I22)"),
                set(1, 11, 8, "2"),
                set(1, 12, 8, "=SUM(I22:J24)"),
            ],
        );
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"FormulaOverrideDetected","cells":[[1,5,2]]},{"kind":"FormulaOverrideDetected","cells":[[1,6,6]]}]"#
        );
    }

    #[test]
    fn overrides_come_from_history_or_copied_neighbours() {
        let mut wb = Workbook::new().unwrap();
        let mut ops: Vec<Edit> = (2..=5).map(|r| set(1, r, 1, &r.to_string())).collect();
        ops.extend((2..=5).map(|r| set(1, r, 2, &format!("=A{r}*2"))));
        ops.push(set(1, 9, 6, "-A9"));
        apply(&mut wb, ops);
        assert_eq!(flags_json(&wb), "[]");
        apply(
            &mut wb,
            vec![set(1, 3, 2, "6"), set(1, 5, 2, "10"), set(1, 9, 6, "-5")],
        );
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"FormulaOverrideDetected","cells":[[1,3,2]]},{"kind":"FormulaOverrideDetected","cells":[[1,5,2]]},{"kind":"FormulaOverrideDetected","cells":[[1,9,6]]}]"#
        );
        apply(&mut wb, vec![set(1, 5, 2, ""), set(1, 9, 6, "=A9")]);
        apply(&mut wb, vec![set(1, 5, 2, "10"), set(1, 9, 6, "7")]);
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"FormulaOverrideDetected","cells":[[1,3,2]]},{"kind":"FormulaOverrideDetected","cells":[[1,9,6]]}]"#
        );
        let mut mixed = Workbook::new().unwrap();
        apply(
            &mut mixed,
            vec![
                set(1, 4, 2, "=A4*2"),
                set(1, 5, 2, "10"),
                set(1, 6, 2, "=A4*2"),
            ],
        );
        assert_eq!(flags_json(&mixed), "[]");
    }

    #[test]
    fn orphan_numbers_beside_a_sum_unless_read() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 2, 1, "1"),
                set(1, 3, 1, "2"),
                set(1, 1, 3, "=SUM(A2:A3)"),
                set(1, 4, 1, "9"),
                set(1, 1, 1, "'7"),
            ],
        );
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"OrphanNumericRow","cells":[[1,4,1]]}]"#
        );
        apply(&mut wb, vec![set(1, 9, 9, "=A4")]);
        assert_eq!(flags_json(&wb), "[]");
    }

    #[test]
    fn selectors_follow_the_branch_ironcalc_takes() {
        let (a1, b1, c1) = ((1, 1, 1), (1, 1, 2), (1, 1, 3));
        let mut wb = Workbook::new().unwrap();
        let formulas = [
            "=IF(SUM(A1)>0,B1,C1)",
            "=CHOOSE(SUM(A1)+1,C1,B1)",
            "=IFERROR(1/SUM(A1),C1)+B1*0",
            "=IFNA(IF(SUM(A1)>0,B1,NA()),C1)",
            "=SWITCH(SUM(A1),1,B1,C1)",
            "=IFS(MAX(A1,0)=1,B1,TRUE,C1)",
            "=IF(AND(ROUND(A1,0)=1,NOT(A1=0)),B1,C1)",
            "=IF(OR(MIN(A1)>0,FALSE),B1,C1)",
            "=IF(AVERAGE(A1)>0,B1,C1)",
            "=IF(ABS(-A1)>0,B1,C1)",
        ];
        let mut ops = vec![set(1, 1, 1, "1"), set(1, 1, 2, "7"), set(1, 1, 3, "2")];
        for (i, f) in formulas.iter().enumerate() {
            ops.push(set(1, 5 + i as i32, 1, f));
        }
        apply(&mut wb, ops);
        for (i, formula) in formulas.iter().enumerate() {
            let target = (1, 5 + i as i32, 1);
            let reads = reads_of(&wb, target, target);
            assert_eq!(reads, vec![a1, b1], "{formula}");
        }
        apply(&mut wb, vec![set(1, 1, 1, "0")]);
        for i in [0, 1, 4, 5, 6, 7, 8, 9] {
            let target = (1, 5 + i as i32, 1);
            let reads = reads_of(&wb, target, target);
            assert_eq!(reads, vec![a1, c1], "{}", formulas[i]);
        }
    }

    #[test]
    fn active_sums_inside_selectors_keep_their_rectangles() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "1"),
                set(1, 2, 1, "9"),
                set(1, 1, 2, "7"),
                set(1, 1, 3, "2"),
                set(1, 1, 4, "=IF(SUM(A1)>0,B1,C1)"),
                set(1, 2, 2, "8"),
                set(1, 3, 2, "8"),
                set(1, 1, 5, "=SUM(OFFSET(B1,SUM(A1),0))"),
                set(1, 1, 6, r#"=INDIRECT("B"&SUM(A1))"#),
            ],
        );
        assert_eq!(
            reads_of(&wb, (1, 1, 4), (1, 1, 4)),
            vec![(1, 1, 1), (1, 1, 2)]
        );
        assert_eq!(
            reads_of(&wb, (1, 1, 5), (1, 1, 5)),
            vec![(1, 1, 1), (1, 2, 2)]
        );
        assert_eq!(
            reads_of(&wb, (1, 1, 6), (1, 1, 6)),
            vec![(1, 1, 1), (1, 1, 2)]
        );
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"OrphanNumericRow","cells":[[1,2,1]]}]"#
        );
        apply(&mut wb, vec![set(1, 1, 1, "2")]);
        assert_eq!(
            reads_of(&wb, (1, 1, 5), (1, 1, 5)),
            vec![(1, 1, 1), (1, 3, 2)]
        );
        assert_eq!(
            reads_of(&wb, (1, 1, 6), (1, 1, 6)),
            vec![(1, 1, 1), (1, 2, 2)]
        );
    }

    #[test]
    fn ironcalc_decides_what_a_selector_reads() {
        let mut wb = Workbook::new().unwrap();
        // Nonfinite results are #NUM! after each node: no arm is read, but
        // the static audit keeps the self-mention.
        apply(&mut wb, vec![set(1, 1, 26, "=IF(1E200*1E200,Z1,17)")]);
        assert_eq!(reads_of(&wb, (1, 1, 26), (1, 1, 26)), vec![]);
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"CircularReference","cells":[[1,1,26]]}]"#
        );
        // #N/A survives INDIRECT and OFFSET, so IFNA takes its fallback.
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "=#N/A"),
                set(1, 1, 10, "701"),
                set(1, 1, 26, "=IFERROR(IFNA(INDIRECT(A1),J1),Z1)"),
                set(1, 2, 26, "=IFERROR(IFNA(OFFSET(B1,A1,0),J1),Z2)"),
            ],
        );
        assert_eq!(
            reads_of(&wb, (1, 1, 26), (1, 1, 26)),
            vec![(1, 1, 1), (1, 1, 10)]
        );
        assert_eq!(
            reads_of(&wb, (1, 2, 26), (1, 2, 26)),
            vec![(1, 1, 1), (1, 1, 10)]
        );
        // MIN() and MAX() with no arguments are 0, not an error.
        apply(&mut wb, vec![set(1, 3, 26, "=IFERROR(MIN(),Z3)")]);
        assert_eq!(reads_of(&wb, (1, 3, 26), (1, 3, 26)), vec![]);
        // A function outside any hand-written interpreter decides as well.
        apply(
            &mut wb,
            vec![
                set(1, 1, 3, "=\"$1,200\""),
                set(1, 4, 26, "=IF(ABS(C1)=1200,J1,Z4)"),
            ],
        );
        assert_eq!(
            reads_of(&wb, (1, 4, 26), (1, 4, 26)),
            vec![(1, 1, 3), (1, 1, 10)]
        );
        // A wrong number of arguments reads nothing, whatever the function.
        apply(&mut wb, vec![set(1, 5, 26, "=NOT(J1,Z5)")]);
        assert_eq!(reads_of(&wb, (1, 5, 26), (1, 5, 26)), vec![]);
        // Each formula mentions itself in an arm it does not take.
        let cycles: Vec<String> = (1..=5)
            .map(|r| format!(r#"{{"kind":"CircularReference","cells":[[1,{r},26]]}}"#))
            .collect();
        assert_eq!(flags_json(&wb), format!("[{}]", cycles.join(",")));
    }

    #[test]
    fn unsettled_selectors_are_possible_not_exact() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![set(1, 1, 10, "7"), set(1, 1, 1, "=IF(RAND()>2,J1,A1)")],
        );
        // The volatile predicate cannot be replayed: no exact proof and a
        // conservative trace with both arms. The static audit reports the
        // self-mention as an ordinary cycle.
        assert!(wb.trace_cell((1, 1, 1)).is_err());
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"CircularReference","cells":[[1,1,1]]}]"#
        );
        let proof = wb.trace_cell_possible((1, 1, 1)).unwrap();
        let node = proof.nodes.iter().find(|n| n.cell == (1, 1, 1)).unwrap();
        assert_eq!(node.certainty, Certainty::Possible);
        assert_eq!(node.reads.as_ref(), &[] as &[Addr]);
        assert_eq!(node.possible_reads, vec![(1, 1, 1), (1, 1, 10)]);
        // An exact neighbour is still traced exactly.
        apply(&mut wb, vec![set(1, 2, 1, "=J1+1")]);
        assert_eq!(reads_of(&wb, (1, 2, 1), (1, 2, 1)), vec![(1, 1, 10)]);
        // A predicate that reads its own cycle may have seen it unfinished.
        apply(
            &mut wb,
            vec![set(1, 1, 1, "=IF(B3>0,J1,0)"), set(1, 3, 2, "=A1")],
        );
        assert!(wb.trace_cell((1, 1, 1)).is_err());
        assert_eq!(
            flags_json(&wb),
            r#"[{"kind":"CircularReference","cells":[[1,1,1],[1,3,2]]}]"#
        );
    }

    #[test]
    fn error_predicates_select_no_arm() {
        // No arm is read, but the static audit keeps the self-mention.
        const SELF_A1: &str = r#"[{"kind":"CircularReference","cells":[[1,1,1]]}]"#;
        let mut wb = Workbook::new().unwrap();
        apply(&mut wb, vec![set(1, 1, 1, "=IF(0^0,A1,17)")]);
        assert_eq!(reads_of(&wb, (1, 1, 1), (1, 1, 1)), vec![]);
        assert_eq!(flags_json(&wb), SELF_A1);
        apply(&mut wb, vec![set(1, 1, 1, "=IF((-8)^(1/3)<0,17,A1)")]);
        assert_eq!(flags_json(&wb), SELF_A1);
        apply(&mut wb, vec![set(1, 1, 1, "=IF(0^1,A1,17)")]);
        assert_eq!(flags_json(&wb), SELF_A1);
        apply(&mut wb, vec![set(1, 1, 1, "=IF(0^-1,A1,17)")]);
        assert_eq!(flags_json(&wb), SELF_A1);
    }

    fn possible_of(wb: &Workbook, cell: Addr) -> (Vec<Addr>, Vec<Addr>) {
        let proof = wb.trace_cell_possible(cell).unwrap();
        let node = proof.nodes.iter().find(|n| n.cell == cell).unwrap();
        (node.reads.as_ref().to_vec(), node.possible_reads.clone())
    }

    #[test]
    fn formula_identity_is_not_frozen_away() {
        let mut wb = Workbook::new().unwrap();
        // Upstream SUBTOTAL skips a cell whose formula is a SUBTOTAL call.
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "=SUBTOTAL(9,7)"),
                set(1, 1, 10, "701"),
                set(1, 1, 11, "702"),
                set(1, 1, 26, "=IF(SUBTOTAL(9,A1)=0,J1,K1)"),
            ],
        );
        assert!(wb.trace_cell((1, 1, 26)).is_err());
        assert_eq!(
            possible_of(&wb, (1, 1, 26)),
            (vec![], vec![(1, 1, 10), (1, 1, 11)])
        );
        apply(&mut wb, vec![set(1, 1, 1, "=7")]);
        assert_eq!(
            reads_of(&wb, (1, 1, 26), (1, 1, 26)),
            vec![(1, 1, 1), (1, 1, 11)]
        );
        // ISFORMULA reads formula identity: never decided exactly.
        apply(
            &mut wb,
            vec![
                set(1, 1, 3, "=SUM(A1)"),
                set(1, 1, 4, "=IF(ISFORMULA(C1),J1,0)"),
            ],
        );
        assert!(wb.trace_cell((1, 1, 4)).is_err());
        assert_eq!(
            possible_of(&wb, (1, 1, 4)),
            (vec![(1, 1, 3)], vec![(1, 1, 10)])
        );
    }

    #[test]
    fn unsettled_addresses_keep_their_destinations() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "7"),
                set(1, 1, 3, "13"),
                set(1, 1, 2, "=INDIRECT(IF(RAND()<2,\"A1\",\"C1\"))"),
                set(1, 2, 2, "=OFFSET(A1,0,IF(RAND()<2,2,0))"),
            ],
        );
        assert!(wb.trace_cell((1, 1, 2)).is_err());
        assert_eq!(
            possible_of(&wb, (1, 1, 2)),
            (vec![], vec![(1, 1, 1), (1, 1, 3)])
        );
        assert_eq!(
            possible_of(&wb, (1, 2, 2)),
            (vec![], vec![(1, 1, 1), (1, 1, 3)])
        );
        apply(&mut wb, vec![set(1, 1, 1, "=B1")]);
        let proof = wb.trace_cell_possible((1, 1, 2)).unwrap();
        let cells: Vec<Addr> = proof.nodes.iter().map(|n| n.cell).collect();
        assert_eq!(cells, vec![(1, 1, 1), (1, 1, 2), (1, 1, 3)]);
        // No enumerable bound: the qualified trace declines.
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "1"),
                set(1, 2, 1, "2"),
                set(1, 3, 1, "5"),
                set(1, 1, 3, "=SUM(A1:A2)"),
                set(1, 1, 2, "=INDIRECT(\"A\"&RANDBETWEEN(1,2))"),
            ],
        );
        assert!(wb.trace_cell((1, 1, 2)).is_err());
        assert!(wb.trace_cell_possible((1, 1, 2)).is_err());
        assert_eq!(
            reads_of(&wb, (1, 1, 3), (1, 1, 3)),
            vec![(1, 1, 1), (1, 2, 1)]
        );
    }

    #[test]
    fn probe_translation_keeps_what_upstream_inspects() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "=3"),
                set(1, 1, 10, "71"),
                set(1, 1, 11, "72"),
                set(1, 3, 1, "=SEQUENCE(2)"),
                set(1, 1, 26, "=IF(ISREF(INDIRECT(\"bad\")),J1,K1)"),
                set(1, 2, 26, "=IF(ISREF(A3#),J1,K1)"),
                set(1, 3, 26, "=IFERROR(SUM(A1#),K1)"),
            ],
        );
        assert_eq!(reads_of(&wb, (1, 1, 26), (1, 1, 26)), vec![(1, 1, 10)]);
        assert_eq!(reads_of(&wb, (1, 2, 26), (1, 2, 26)), vec![(1, 1, 11)]);
        assert_eq!(reads_of(&wb, (1, 3, 26), (1, 3, 26)), vec![(1, 1, 1)]);
    }

    #[test]
    fn indirect_converts_its_argument_as_upstream_does() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 1, 1, "=\"J1\""),
                set(1, 1, 10, "71"),
                set(1, 1, 2, "=1/0"),
                set(1, 5, 4, "=INDIRECT(A1:A1)"),
                set(1, 6, 4, "=INDIRECT(INDIRECT(\"A1\"))"),
                set(1, 7, 4, "=INDIRECT(\"R[-6]C[6]\",FALSE)"),
            ],
        );
        assert_eq!(
            reads_of(&wb, (1, 5, 4), (1, 5, 4)),
            vec![(1, 1, 1), (1, 1, 10)]
        );
        assert_eq!(
            reads_of(&wb, (1, 6, 4), (1, 6, 4)),
            vec![(1, 1, 1), (1, 1, 10)]
        );
        assert_eq!(reads_of(&wb, (1, 7, 4), (1, 7, 4)), vec![(1, 1, 10)]);
        // A failed conversion returns before the mode is read.
        apply(
            &mut wb,
            vec![set(1, 1, 1, "=NA()"), set(1, 5, 4, "=INDIRECT(A1:A1,B1)")],
        );
        assert_eq!(reads_of(&wb, (1, 5, 4), (1, 5, 4)), vec![(1, 1, 1)]);
        // Nesting depth is not capped.
        let mut expression = "INDIRECT(\"C1\")".to_string();
        let mut ops = vec![];
        for n in 1..=12 {
            ops.push(set(1, n, 3, &(n + 1).to_string()));
            expression = format!("INDIRECT(\"C\"&SUM({expression}))");
        }
        ops.push(set(1, 1, 5, &format!("=SUM({expression})")));
        apply(&mut wb, ops);
        assert_eq!(
            reads_of(&wb, (1, 1, 5), (1, 1, 5)),
            (1..=13).map(|n| (1, n, 3)).collect::<Vec<_>>()
        );
    }

    #[test]
    fn rejected_implicit_intersections_read_nothing() {
        let mut wb = Workbook::new().unwrap();
        apply(
            &mut wb,
            vec![
                set(1, 5, 4, "12"),
                set(1, 1, 10, "71"),
                set(1, 5, 6, "=IFERROR(@C5:E5,J1)"),
                set(1, 2, 4, "=IFERROR(@C5:E5,J1)"),
            ],
        );
        assert_eq!(reads_of(&wb, (1, 5, 6), (1, 5, 6)), vec![(1, 1, 10)]);
        assert_eq!(reads_of(&wb, (1, 2, 4), (1, 2, 4)), vec![(1, 5, 4)]);
    }

    #[test]
    fn templates_ignore_range_spelling_but_keep_unary_scope() {
        let override_at = |cells: [&str; 3]| {
            let mut wb = Workbook::new().unwrap();
            let mut ops: Vec<Edit> = [1, 3]
                .iter()
                .flat_map(|r| [set(1, *r, 1, "1"), set(1, *r, 2, "1")])
                .collect();
            for (i, input) in cells.iter().enumerate() {
                ops.push(set(1, 1 + i as i32, 3, input));
            }
            apply(&mut wb, ops);
            flags_json(&wb) == r#"[{"kind":"FormulaOverrideDetected","cells":[[1,2,3]]}]"#
        };
        assert!(override_at(["=SUM(A1:B1)", "2", "=SUM(A3 : B3)"]));
        assert!(override_at(["=SUM(A1:B1)", "2", "=SUM((A3):B3)"]));
        assert!(override_at(["=SUM( A1 : (B1) )", "2", "=SUM(A3:B3)"]));
        assert!(override_at(["=SUM($A$1:B1)", "2", "=SUM(($A$1) :B3)"]));
        assert!(override_at(["=+(A1+B1)", "2", "=+((A3)+B3)"]));
        assert!(override_at(["=-+A1+B1", "2", "=-(+A3)+B3"]));
        assert!(!override_at(["=+(1+2)", "3", "=+1+2"]));
        assert!(!override_at(["=+(A1+B1)", "2", "=+A3+B3"]));
        assert!(!override_at(["=+-A1+B1", "2", "=-+A3+B3"]));
        assert!(!override_at(["=SUM(B1:A1)", "2", "=SUM(A3:B3)"]));
        assert!(!override_at(["=A1+B1", "2", "=+A3+B3"]));
    }
}
