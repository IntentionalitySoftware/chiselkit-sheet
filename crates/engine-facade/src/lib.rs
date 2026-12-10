//! M6 spike: a locked domain-tool runtime generated from `app.facade.json`.
//!
//! `FacadeRuntime` owns its `engine_core::Workbook` privately. The only ways
//! in are the declared tools: an update tool turns its validated parameters
//! into one `apply_batch` and reports the declared outputs that moved; a read
//! tool reports declared outputs; an explain tool walks lineage from a
//! declared output. No cell coordinate is ever accepted from a caller.

mod refs;
mod spec;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};

use engine_core::{CellValue, Edit, MutationDiff, RowDelta, Workbook};
use serde_json::{json, Map, Value};

use refs::{a1, Cell, Range};
pub use spec::Spec;
use spec::{ToolKind, ToolSpec, ValueType};

const MIN_TOOLS: usize = 3;
const MAX_TOOLS: usize = 8;

struct Input {
    range: Range,
    value_type: ValueType,
    unit: Option<String>,
    labels: Option<Vec<String>>,
    minimum: Option<f64>,
    maximum: Option<f64>,
    choices: Option<Vec<String>>,
    description: Option<String>,
}

struct Output {
    range: Range,
    unit: Option<String>,
    labels: Option<Vec<String>>,
}

pub struct FacadeRuntime {
    book: Workbook,
    spec: Spec,
    catalog: Vec<(u32, String)>,
    inputs: BTreeMap<String, Input>,
    outputs: BTreeMap<String, Output>,
    /// Which output (and position in it) a cell belongs to.
    output_cells: HashMap<Cell, (String, usize)>,
    input_cells: HashMap<Cell, (String, usize)>,
    tools: Vec<Value>,
    journal: Vec<RowDelta>,
}

#[derive(Debug)]
struct CallError {
    code: &'static str,
    message: String,
}

fn err(code: &'static str, message: impl Into<String>) -> CallError {
    CallError {
        code,
        message: message.into(),
    }
}

fn is_ident(s: &str) -> bool {
    let mut chars = s.chars();
    matches!(chars.next(), Some('a'..='z'))
        && s.len() <= 64
        && chars.all(|c| matches!(c, 'a'..='z' | '0'..='9' | '_'))
}

/// FNV-1a-64 over every authored input, in stable address order.
pub fn fingerprint(book: &Workbook) -> String {
    let mut cells = book.cell_addresses();
    cells.sort_unstable();
    cells.dedup();
    let mut text = String::new();
    for (s, r, c) in cells {
        if let Ok(Some(input)) = book.cell_input(s, r, c) {
            text.push_str(&format!("{s}\u{1}{r}\u{1}{c}\u{1}{input}\u{2}"));
        }
    }
    format!("fnv64:{}", engine_core::formula_hash(&text))
}

fn json_value(v: &CellValue) -> Value {
    match v {
        CellValue::Blank => Value::Null,
        CellValue::Number(n) => serde_json::Number::from_f64(*n).map_or(Value::Null, Value::Number),
        CellValue::Text(t) => Value::String(t.clone()),
        CellValue::Boolean(b) => Value::Bool(*b),
        CellValue::Error(e) => json!({ "error": e }),
    }
}

/// Shortest text that IronCalc parses back to exactly `n`.
fn number_input(n: f64) -> String {
    let s = format!("{n}");
    if s == "-0" {
        "0".into()
    } else {
        s
    }
}

/// Applies a unit scale with one correctly rounded operation, so `9` percent
/// becomes exactly the double nearest 0.09 rather than `9 * 0.01`.
fn apply_scale(v: f64, scale: f64) -> f64 {
    let inverse = 1.0 / scale;
    if scale < 1.0 && (inverse - inverse.round()).abs() < 1e-9 {
        v / inverse.round()
    } else {
        v * scale
    }
}

impl FacadeRuntime {
    pub fn load(
        book_ops_json: &str,
        facade_json: &str,
        clock_ms: i64,
        seed: u64,
    ) -> Result<Self, String> {
        let ops: Vec<Edit> =
            serde_json::from_str(book_ops_json).map_err(|e| format!("book: {e}"))?;
        let spec: Spec = serde_json::from_str(facade_json).map_err(|e| format!("facade: {e}"))?;
        let mut book = Workbook::new()?;
        book.apply_batch(ops, clock_ms, seed)?;
        Self::compile(book, spec)
    }

    pub fn restore(
        book_ops_json: &str,
        facade_json: &str,
        journal_json: &str,
    ) -> Result<Self, String> {
        let journal: Vec<RowDelta> =
            serde_json::from_str(journal_json).map_err(|e| format!("journal: {e}"))?;
        let first = journal.first().map_or((0, 0), |d| (d.clock_ms, d.seed));
        let mut rt = Self::load(book_ops_json, facade_json, first.0, first.1)?;
        for delta in journal {
            let (diff, applied) =
                rt.book
                    .apply_batch(delta.ops.clone(), delta.clock_ms, delta.seed)?;
            if diff.tx_id != delta.tx_id {
                return Err(format!(
                    "journal tx {} replayed as tx {}",
                    delta.tx_id, diff.tx_id
                ));
            }
            rt.journal.push(applied);
        }
        Ok(rt)
    }

    /// Validates the facade against the workbook and generates the tool list.
    fn compile(book: Workbook, spec: Spec) -> Result<Self, String> {
        let catalog = book.sheet_catalog();
        if !is_ident(&spec.facade) {
            return Err(format!(
                "facade name '{}' must match ^[a-z][a-z0-9_]{{0,63}}$",
                spec.facade
            ));
        }
        if let Some(pin) = &spec.pin {
            let actual = fingerprint(&book);
            if *pin != actual {
                return Err(format!(
                    "workbook fingerprint {actual} does not match pin {pin}"
                ));
            }
        }
        let n = spec.tools.len();
        if !(MIN_TOOLS..=MAX_TOOLS).contains(&n) {
            return Err(format!(
                "a facade exposes {MIN_TOOLS}-{MAX_TOOLS} tools, found {n}"
            ));
        }

        let mut inputs = BTreeMap::new();
        let mut input_cells = HashMap::new();
        for (name, s) in &spec.inputs {
            if !is_ident(name) {
                return Err(format!("input name '{name}' is not an identifier"));
            }
            let range = refs::parse_ref(&s.reference, &catalog)
                .map_err(|e| format!("input {name}: {e}"))?;
            if let Some(labels) = &s.labels {
                if labels.len() != range.len() {
                    return Err(format!(
                        "input {name}: {} labels for {} cells",
                        labels.len(),
                        range.len()
                    ));
                }
            }
            for (i, cell) in range.cells().into_iter().enumerate() {
                let authored = book.cell_input(cell.0, cell.1, cell.2)?;
                if authored
                    .as_deref()
                    .is_some_and(|t| t.starts_with(['=', '+', '-']) && t.parse::<f64>().is_err())
                {
                    return Err(format!(
                        "input {name}: {} holds a formula; inputs must bind literal cells",
                        a1(&range.sheet, cell.1, cell.2)
                    ));
                }
                if let Some((other, _)) = input_cells.insert(cell, (name.clone(), i)) {
                    return Err(format!(
                        "inputs {other} and {name} overlap at {}",
                        a1(&range.sheet, cell.1, cell.2)
                    ));
                }
            }
            inputs.insert(
                name.clone(),
                Input {
                    range,
                    value_type: s.value_type,
                    unit: s.unit.clone(),
                    labels: s.labels.clone(),
                    minimum: s.minimum,
                    maximum: s.maximum,
                    choices: s.choices.clone(),
                    description: s.description.clone(),
                },
            );
        }

        let mut outputs = BTreeMap::new();
        let mut output_cells = HashMap::new();
        for (name, s) in &spec.outputs {
            if !is_ident(name) || inputs.contains_key(name) {
                return Err(format!("output name '{name}' is not a unique identifier"));
            }
            let range = refs::parse_ref(&s.reference, &catalog)
                .map_err(|e| format!("output {name}: {e}"))?;
            for (i, cell) in range.cells().into_iter().enumerate() {
                if input_cells.contains_key(&cell) {
                    return Err(format!("output {name} overlaps an input"));
                }
                output_cells.entry(cell).or_insert((name.clone(), i));
            }
            outputs.insert(
                name.clone(),
                Output {
                    range,
                    unit: s.unit.clone(),
                    labels: s.labels.clone(),
                },
            );
        }

        for c in &spec.constraints {
            for side in [&c.left, &c.right] {
                let input = inputs
                    .get(side)
                    .ok_or_else(|| format!("constraint refers to unknown input {side}"))?;
                if input.range.len() != 1 || input.value_type != ValueType::Number {
                    return Err(format!("constraint input {side} must be one number"));
                }
            }
            if !matches!(c.op.as_str(), ">" | ">=" | "<" | "<=") {
                return Err(format!("constraint op '{}' is not one of > >= < <=", c.op));
            }
        }
        for g in &spec.guards.outputs_must_not_error {
            if !outputs.contains_key(g) {
                return Err(format!("guard refers to unknown output {g}"));
            }
        }

        let mut rt = Self {
            book,
            spec,
            catalog,
            inputs,
            outputs,
            output_cells,
            input_cells,
            tools: Vec::new(),
            journal: Vec::new(),
        };
        let mut seen = HashSet::new();
        let mut tools = Vec::new();
        for t in &rt.spec.tools {
            if !is_ident(&t.name) || !seen.insert(t.name.clone()) {
                return Err(format!("tool name '{}' is not a unique identifier", t.name));
            }
            tools.push(rt.tool_definition(t)?);
        }
        rt.tools = tools;
        Ok(rt)
    }

    fn scalar_schema(
        &self,
        input: &Input,
        scale: Option<f64>,
        min: Option<f64>,
        max: Option<f64>,
    ) -> Value {
        let mut s = Map::new();
        match input.value_type {
            ValueType::Number => {
                s.insert("type".into(), "number".into());
            }
            ValueType::Integer => {
                s.insert("type".into(), "integer".into());
            }
            ValueType::Boolean => {
                s.insert("type".into(), "boolean".into());
            }
            ValueType::Text => {
                s.insert("type".into(), "string".into());
                s.insert("maxLength".into(), 1024.into());
                if let Some(choices) = &input.choices {
                    s.insert("enum".into(), json!(choices));
                }
            }
        }
        if matches!(input.value_type, ValueType::Number | ValueType::Integer) {
            let to_param = |v: f64| match scale {
                Some(k) => v / k,
                None => v,
            };
            if let Some(m) = min.or(input.minimum.map(to_param)) {
                s.insert("minimum".into(), json!(m));
            }
            if let Some(m) = max.or(input.maximum.map(to_param)) {
                s.insert("maximum".into(), json!(m));
            }
        }
        Value::Object(s)
    }

    fn tool_definition(&self, t: &ToolSpec) -> Result<Value, String> {
        let mut properties = Map::new();
        let mut required = Vec::new();
        let out_schema;
        match t.kind {
            ToolKind::Update => {
                if t.params.is_empty() {
                    return Err(format!("update tool {} binds no parameters", t.name));
                }
                let mut bound = HashSet::new();
                for (pname, p) in &t.params {
                    if !is_ident(pname) {
                        return Err(format!(
                            "tool {}: parameter '{pname}' is not an identifier",
                            t.name
                        ));
                    }
                    let input = self
                        .inputs
                        .get(&p.input)
                        .ok_or_else(|| format!("tool {}: unknown input {}", t.name, p.input))?;
                    if !bound.insert(&p.input) {
                        return Err(format!("tool {}: input {} bound twice", t.name, p.input));
                    }
                    if p.scale.is_some() && !matches!(input.value_type, ValueType::Number) {
                        return Err(format!("tool {}: scale needs a number input", t.name));
                    }
                    let mut item = self.scalar_schema(input, p.scale, p.minimum, p.maximum);
                    let unit = p.unit.as_ref().or(input.unit.as_ref());
                    let mut desc = p
                        .description
                        .clone()
                        .or(input.description.clone())
                        .unwrap_or_default();
                    if let Some(u) = unit {
                        desc.push_str(&format!(" Unit: {u}."));
                    }
                    let schema = if input.range.len() == 1 {
                        item["description"] = desc.trim().into();
                        item
                    } else {
                        if let Some(labels) = &input.labels {
                            desc.push_str(&format!(" Order: {}.", labels.join(", ")));
                        }
                        json!({
                            "type": "array",
                            "items": item,
                            "minItems": input.range.len(),
                            "maxItems": input.range.len(),
                            "description": desc.trim(),
                        })
                    };
                    properties.insert(pname.clone(), schema);
                    if p.required {
                        required.push(pname.clone());
                    }
                }
                for o in t.returns.iter().flatten() {
                    if !self.outputs.contains_key(o) {
                        return Err(format!("tool {}: unknown output {o}", t.name));
                    }
                }
                out_schema = json!({
                    "type": "object",
                    "properties": {
                        "tx_id": { "type": "integer" },
                        "applied": { "type": "object" },
                        "moved": { "type": "object", "description": "Declared outputs whose value moved: before, after, delta, unit." }
                    },
                    "required": ["tx_id", "applied", "moved"]
                });
            }
            ToolKind::Read => {
                if !t.params.is_empty() {
                    return Err(format!("read tool {} takes no parameters", t.name));
                }
                for o in t.returns.iter().flatten() {
                    if !self.outputs.contains_key(o) {
                        return Err(format!("tool {}: unknown output {o}", t.name));
                    }
                }
                out_schema = json!({
                    "type": "object",
                    "properties": { "kpis": { "type": "object" }, "inputs": { "type": "object" } },
                    "required": ["kpis"]
                });
            }
            ToolKind::Explain => {
                if t.targets.is_empty() {
                    return Err(format!("explain tool {} has no targets", t.name));
                }
                for o in &t.targets {
                    if !self.outputs.contains_key(o) {
                        return Err(format!("tool {}: unknown target {o}", t.name));
                    }
                }
                properties.insert("kpi".into(), json!({ "type": "string", "enum": t.targets, "description": "The KPI to explain." }));
                required.push("kpi".into());
                out_schema = json!({
                    "type": "object",
                    "properties": {
                        "kpi": { "type": "string" },
                        "value": { "anyOf": [{ "type": "number" }, { "type": "array" }, { "type": "object" }] },
                        "drivers": { "type": "array" },
                        "via": { "type": "array" },
                        "constants": { "type": "array" }
                    },
                    "required": ["kpi", "value", "drivers"]
                });
            }
        }
        let mut input_schema =
            json!({ "type": "object", "properties": properties, "additionalProperties": false });
        if !required.is_empty() {
            input_schema["required"] = json!(required);
        } else if t.kind == ToolKind::Update {
            input_schema["minProperties"] = json!(1);
        }
        let read_only = t.kind != ToolKind::Update;
        let mut tool = json!({
            "name": t.name,
            "description": t.description,
            "inputSchema": input_schema,
            "outputSchema": out_schema,
            "annotations": {
                "readOnlyHint": read_only,
                "destructiveHint": false,
                "idempotentHint": true,
                "openWorldHint": false
            }
        });
        if let Some(title) = &t.title {
            tool["title"] = title.clone().into();
            tool["annotations"]["title"] = title.clone().into();
        }
        Ok(tool)
    }

    pub fn tools(&self) -> Vec<Value> {
        self.tools.clone()
    }

    pub fn tools_json(&self) -> String {
        serde_json::to_string(&self.tools).unwrap()
    }

    pub fn journal_json(&self) -> String {
        serde_json::to_string(&self.journal).unwrap()
    }

    /// RowDeltas committed after the first `n`, for append-only persistence.
    pub fn journal_since(&self, n: usize) -> String {
        serde_json::to_string(&self.journal[n.min(self.journal.len())..]).unwrap()
    }

    pub fn fingerprint(&self) -> String {
        fingerprint(&self.book)
    }

    pub fn call_json(&mut self, name: &str, args_json: &str, clock_ms: i64, seed: u64) -> String {
        let args = if args_json.trim().is_empty() {
            Value::Object(Map::new())
        } else {
            match serde_json::from_str::<Value>(args_json) {
                Ok(v) => v,
                Err(e) => return json!({"ok": false, "error": {"code": "invalid_params", "message": format!("arguments are not JSON: {e}")}}).to_string(),
            }
        };
        self.call(name, &args, clock_ms, seed).to_string()
    }

    /// Dispatches a tool call. Never panics on caller input.
    pub fn call(&mut self, name: &str, args: &Value, clock_ms: i64, seed: u64) -> Value {
        let result = match self.spec.tools.iter().position(|t| t.name == name) {
            None => Err(err("unknown_tool", format!("Unknown tool: {name}"))),
            Some(i) => {
                let args = match args {
                    Value::Null => Map::new(),
                    Value::Object(m) => m.clone(),
                    _ => {
                        return json!({"ok": false, "error": {"code": "invalid_params", "message": "arguments must be an object"}})
                    }
                };
                match self.spec.tools[i].kind {
                    ToolKind::Update => self.update(i, &args, clock_ms, seed),
                    ToolKind::Read => self.read(i, &args),
                    ToolKind::Explain => self.explain(i, &args),
                }
            }
        };
        match result {
            Ok((structured, text)) => json!({"ok": true, "structured": structured, "text": text}),
            Err(e) => json!({"ok": false, "error": {"code": e.code, "message": e.message}}),
        }
    }

    fn index(&self, sheet_id: u32) -> u32 {
        self.catalog
            .iter()
            .position(|(id, _)| *id == sheet_id)
            .unwrap() as u32
    }

    fn sheet_name(&self, sheet_id: u32) -> &str {
        &self
            .catalog
            .iter()
            .find(|(id, _)| *id == sheet_id)
            .unwrap()
            .1
    }

    fn value(&self, cell: Cell) -> CellValue {
        self.book
            .cell_value(self.index(cell.0), cell.1, cell.2)
            .unwrap_or(CellValue::Blank)
    }

    fn range_json(&self, range: &Range, values: impl Fn(Cell) -> CellValue) -> Value {
        let vals: Vec<Value> = range
            .cells()
            .into_iter()
            .map(|c| json_value(&values(c)))
            .collect();
        let (rows, cols) = range.shape();
        if vals.len() == 1 {
            vals.into_iter().next().unwrap()
        } else if rows == 1 || cols == 1 {
            Value::Array(vals)
        } else {
            Value::Array(
                vals.chunks(cols)
                    .map(|r| Value::Array(r.to_vec()))
                    .collect(),
            )
        }
    }

    fn input_number(&self, name: &str) -> Option<f64> {
        let input = &self.inputs[name];
        match self.value(input.range.cells()[0]) {
            CellValue::Number(n) => Some(n),
            _ => None,
        }
    }

    fn update(
        &mut self,
        i: usize,
        args: &Map<String, Value>,
        clock_ms: i64,
        seed: u64,
    ) -> Result<(Value, String), CallError> {
        let tool = &self.spec.tools[i];
        for key in args.keys() {
            if !tool.params.contains_key(key) {
                return Err(err(
                    "invalid_params",
                    format!(
                        "unknown parameter '{key}'; expected one of {:?}",
                        tool.params.keys().collect::<Vec<_>>()
                    ),
                ));
            }
        }
        if args.is_empty() {
            return Err(err("invalid_params", "pass at least one parameter"));
        }
        let mut proposed: BTreeMap<String, Vec<String>> = BTreeMap::new();
        let mut proposed_numbers: HashMap<String, f64> = HashMap::new();
        for (pname, p) in &tool.params {
            let Some(arg) = args.get(pname) else {
                if p.required {
                    return Err(err(
                        "invalid_params",
                        format!("missing required parameter '{pname}'"),
                    ));
                }
                continue;
            };
            let input = &self.inputs[&p.input];
            let n = input.range.len();
            let items: Vec<&Value> = if n == 1 {
                vec![arg]
            } else {
                match arg.as_array() {
                    Some(a) if a.len() == n => a.iter().collect(),
                    _ => {
                        return Err(err(
                            "invalid_params",
                            format!("'{pname}' must be an array of exactly {n} values"),
                        ))
                    }
                }
            };
            let mut cell_inputs = Vec::with_capacity(n);
            for (k, item) in items.into_iter().enumerate() {
                let at = if n == 1 {
                    pname.clone()
                } else {
                    format!("{pname}[{k}]")
                };
                let text = match input.value_type {
                    ValueType::Number | ValueType::Integer => {
                        let v = item.as_f64().filter(|v| v.is_finite()).ok_or_else(|| {
                            err("invalid_params", format!("'{at}' must be a finite number"))
                        })?;
                        if input.value_type == ValueType::Integer && v.fract() != 0.0 {
                            return Err(err(
                                "invalid_params",
                                format!("'{at}' must be an integer"),
                            ));
                        }
                        if let Some(m) = p.minimum.filter(|m| v < *m) {
                            return Err(err(
                                "invalid_params",
                                format!("'{at}' = {v} is below the minimum {m}"),
                            ));
                        }
                        if let Some(m) = p.maximum.filter(|m| v > *m) {
                            return Err(err(
                                "invalid_params",
                                format!("'{at}' = {v} is above the maximum {m}"),
                            ));
                        }
                        let v = p.scale.map_or(v, |k| apply_scale(v, k));
                        if let Some(m) = input.minimum.filter(|m| v < *m) {
                            return Err(err(
                                "invalid_params",
                                format!(
                                    "'{at}' is below the minimum {m} {}",
                                    input.unit.as_deref().unwrap_or("")
                                ),
                            ));
                        }
                        if let Some(m) = input.maximum.filter(|m| v > *m) {
                            return Err(err(
                                "invalid_params",
                                format!(
                                    "'{at}' is above the maximum {m} {}",
                                    input.unit.as_deref().unwrap_or("")
                                ),
                            ));
                        }
                        if n == 1 {
                            proposed_numbers.insert(p.input.clone(), v);
                        }
                        number_input(v)
                    }
                    ValueType::Boolean => match item.as_bool() {
                        Some(true) => "TRUE".into(),
                        Some(false) => "FALSE".into(),
                        None => {
                            return Err(err("invalid_params", format!("'{at}' must be a boolean")))
                        }
                    },
                    ValueType::Text => {
                        let s = item.as_str().ok_or_else(|| {
                            err("invalid_params", format!("'{at}' must be a string"))
                        })?;
                        if s.chars().count() > 1024 {
                            return Err(err(
                                "invalid_params",
                                format!("'{at}' is longer than 1024 characters"),
                            ));
                        }
                        if let Some(choices) = &input.choices {
                            if !choices.iter().any(|c| c == s) {
                                return Err(err(
                                    "invalid_params",
                                    format!("'{at}' must be one of {choices:?}"),
                                ));
                            }
                        }
                        // A leading apostrophe forces text: no formula injection.
                        format!("'{s}")
                    }
                };
                cell_inputs.push(text);
            }
            proposed.insert(p.input.clone(), cell_inputs);
        }

        for c in &self.spec.constraints {
            let get = |name: &str| {
                proposed_numbers
                    .get(name)
                    .copied()
                    .or_else(|| self.input_number(name))
            };
            let (Some(l), Some(r)) = (get(&c.left), get(&c.right)) else {
                continue;
            };
            let ok = match c.op.as_str() {
                ">" => l > r + c.margin,
                ">=" => l >= r + c.margin,
                "<" => l < r - c.margin,
                _ => l <= r - c.margin,
            };
            if !ok {
                return Err(err(
                    "constraint_violation",
                    format!(
                        "{} ({} = {l}, {} = {r}); nothing was changed",
                        c.message, c.left, c.right
                    ),
                ));
            }
        }

        let mut ops = Vec::new();
        let mut prior = Vec::new();
        for (name, texts) in &proposed {
            for (cell, text) in self.inputs[name].range.cells().into_iter().zip(texts) {
                prior.push(Edit::Set {
                    sheet_id: cell.0,
                    row: cell.1,
                    col: cell.2,
                    input: self
                        .book
                        .cell_input(cell.0, cell.1, cell.2)
                        .ok()
                        .flatten()
                        .unwrap_or_default(),
                });
                ops.push(Edit::Set {
                    sheet_id: cell.0,
                    row: cell.1,
                    col: cell.2,
                    input: text.clone(),
                });
            }
        }
        let (diff, delta) = self
            .book
            .apply_batch(ops, clock_ms, seed)
            .map_err(|e| err("engine", e))?;
        self.journal.push(delta);

        let broken: Vec<&String> = self
            .spec
            .guards
            .outputs_must_not_error
            .iter()
            .filter(|g| {
                self.outputs[*g]
                    .range
                    .cells()
                    .into_iter()
                    .any(|c| matches!(self.value(c), CellValue::Error(_)))
            })
            .collect();
        if !broken.is_empty() {
            let msg = format!("would make {broken:?} an error");
            let (undo, delta) = self
                .book
                .apply_batch(prior, clock_ms, seed)
                .map_err(|e| err("engine", e))?;
            self.journal.push(delta);
            return Err(err(
                "constraint_violation",
                format!(
                    "{msg}; rolled back by compensating tx {} (tx {} undone)",
                    undo.tx_id, diff.tx_id
                ),
            ));
        }

        let moved = self.moved(&diff, self.spec.tools[i].returns.as_ref());
        let applied: Map<String, Value> = args.clone();
        let text = format!("tx {}: {}", diff.tx_id, summarize(&moved));
        Ok((
            json!({ "tx_id": diff.tx_id, "applied": applied, "moved": moved }),
            text,
        ))
    }

    /// Declared outputs with at least one moved cell, before and after.
    fn moved(&self, diff: &MutationDiff, returns: Option<&Vec<String>>) -> Map<String, Value> {
        let mut before: HashMap<Cell, CellValue> = HashMap::new();
        let mut touched: BTreeSet<&str> = BTreeSet::new();
        for ch in diff
            .changed_inputs
            .iter()
            .chain(&diff.recomputed_dependents)
        {
            let cell = (ch.sheet_id, ch.row, ch.col);
            if let Some((name, _)) = self.output_cells.get(&cell) {
                if !matches!((&ch.before, &ch.after), (CellValue::Number(a), CellValue::Number(b)) if a.to_bits() == b.to_bits())
                    && ch.before != ch.after
                {
                    touched.insert(name);
                    before.insert(cell, ch.before.clone());
                }
            }
        }
        let mut out = Map::new();
        let wanted = |n: &String| touched.contains(n.as_str());
        for name in self
            .spec
            .outputs
            .keys()
            .filter(|n| wanted(n) && returns.map_or(true, |r| r.contains(n)))
        {
            let o = &self.outputs[name];
            let after = self.range_json(&o.range, |c| self.value(c));
            let prev = self.range_json(&o.range, |c| {
                before.get(&c).cloned().unwrap_or_else(|| self.value(c))
            });
            let mut entry = json!({ "before": prev, "after": after });
            if let (Some(a), Some(b)) = (entry["after"].as_f64(), entry["before"].as_f64()) {
                entry["delta"] = json!(a - b);
            }
            if let Some(u) = &o.unit {
                entry["unit"] = u.clone().into();
            }
            if let Some(l) = &o.labels {
                entry["labels"] = json!(l);
            }
            out.insert(name.clone(), entry);
        }
        out
    }

    fn read(&self, i: usize, args: &Map<String, Value>) -> Result<(Value, String), CallError> {
        if let Some(k) = args.keys().next() {
            return Err(err("invalid_params", format!("unknown parameter '{k}'")));
        }
        let tool = &self.spec.tools[i];
        let names: Vec<&String> = match &tool.returns {
            Some(r) => r.iter().collect(),
            None => self.spec.outputs.keys().collect(),
        };
        let mut kpis = Map::new();
        for n in names {
            let o = &self.outputs[n];
            let mut e = json!({ "value": self.range_json(&o.range, |c| self.value(c)) });
            if let Some(u) = &o.unit {
                e["unit"] = u.clone().into();
            }
            if let Some(l) = &o.labels {
                e["labels"] = json!(l);
            }
            kpis.insert(n.clone(), e);
        }
        let text = kpis
            .iter()
            .map(|(k, v)| format!("{k}={}", fmt_value(&v["value"])))
            .collect::<Vec<_>>()
            .join(", ");
        let mut out = json!({ "kpis": kpis });
        if tool.include_inputs {
            let mut inputs = Map::new();
            for (n, input) in &self.inputs {
                let mut e = json!({ "value": self.range_json(&input.range, |c| self.value(c)) });
                if let Some(u) = &input.unit {
                    e["unit"] = u.clone().into();
                }
                inputs.insert(n.clone(), e);
            }
            out["inputs"] = Value::Object(inputs);
        }
        Ok((out, text))
    }

    fn explain(&self, i: usize, args: &Map<String, Value>) -> Result<(Value, String), CallError> {
        let tool = &self.spec.tools[i];
        for key in args.keys() {
            if key != "kpi" {
                return Err(err("invalid_params", format!("unknown parameter '{key}'")));
            }
        }
        let kpi = args
            .get("kpi")
            .and_then(Value::as_str)
            .ok_or_else(|| err("invalid_params", "missing required parameter 'kpi'"))?;
        if !tool.targets.iter().any(|t| t == kpi) {
            return Err(err(
                "invalid_params",
                format!("'kpi' must be one of {:?}", tool.targets),
            ));
        }
        let trace = tool.trace.clone().unwrap_or(spec::TraceSpec {
            expose_cells: false,
            max_cells: 500,
        });
        let target = &self.outputs[kpi];

        // Stand-in for M3 trace_cell: walk formula text back to literal leaves.
        let mut queue: VecDeque<Cell> = target.range.cells().into();
        let mut seen: HashSet<Cell> = queue.iter().copied().collect();
        let mut formulas = Vec::new();
        let mut drivers: BTreeMap<String, usize> = BTreeMap::new();
        let mut via: BTreeSet<String> = BTreeSet::new();
        let mut constants = Vec::new();
        let mut truncated = false;
        while let Some(cell) = queue.pop_front() {
            let authored = self.book.cell_input(cell.0, cell.1, cell.2).ok().flatten();
            if let Some((name, _)) = self.output_cells.get(&cell) {
                if name != kpi {
                    via.insert(name.clone());
                }
            }
            match authored {
                Some(f) if f.starts_with('=') => {
                    if formulas.len() < trace.max_cells {
                        formulas.push(json!({ "ref": a1(self.sheet_name(cell.0), cell.1, cell.2), "formula": f, "value": json_value(&self.value(cell)) }));
                    } else {
                        truncated = true;
                    }
                    for p in refs::precedents(&f, cell.0, &self.catalog, 10_000) {
                        if seen.insert(p) {
                            queue.push_back(p);
                        }
                    }
                }
                Some(literal) => {
                    if let Some((name, _)) = self.input_cells.get(&cell) {
                        *drivers.entry(name.clone()).or_default() += 1;
                    } else if matches!(self.value(cell), CellValue::Number(_)) {
                        let label = self
                            .book
                            .cell_input(cell.0, cell.1, 2)
                            .ok()
                            .flatten()
                            .filter(|l| !l.starts_with('='));
                        constants.push(json!({ "ref": a1(self.sheet_name(cell.0), cell.1, cell.2), "value": json_value(&self.value(cell)), "label": label, "authored": literal }));
                    }
                }
                None => {}
            }
        }
        let drivers: Vec<Value> = drivers
            .into_iter()
            .map(|(name, used)| {
                let input = &self.inputs[&name];
                json!({ "input": name, "value": self.range_json(&input.range, |c| self.value(c)), "unit": input.unit, "cells_used": used, "settable": self.settable_by(&name) })
            })
            .collect();
        let value = self.range_json(&target.range, |c| self.value(c));
        let mut out = json!({
            "kpi": kpi,
            "value": value,
            "unit": target.unit,
            "drivers": drivers,
            "via": via,
            "constants": constants,
            "formula_cells": formulas.len(),
            "lineage": { "engine": "spike-text-walker", "note": "stand-in for M3 trace_cell; blind to defined names, INDIRECT and OFFSET" }
        });
        if trace.expose_cells {
            out["cells"] = Value::Array(formulas);
            out["truncated"] = truncated.into();
        }
        let text = format!(
            "{kpi} = {} depends on {} declared input(s) via {} and {} undeclared constant(s)",
            fmt_value(&out["value"]),
            out["drivers"].as_array().map_or(0, Vec::len),
            if via.is_empty() {
                "no other KPI".to_string()
            } else {
                via.iter().cloned().collect::<Vec<_>>().join(", ")
            },
            out["constants"].as_array().map_or(0, Vec::len)
        );
        Ok((out, text))
    }

    fn settable_by(&self, input: &str) -> Vec<String> {
        self.spec
            .tools
            .iter()
            .filter(|t| t.params.values().any(|p| p.input == input))
            .map(|t| t.name.clone())
            .collect()
    }
}

fn fmt_value(v: &Value) -> String {
    match v {
        Value::Number(n) => {
            let f = n.as_f64().unwrap_or(0.0);
            if f.abs() >= 100.0 {
                format!("{f:.1}")
            } else {
                format!("{f:.4}")
            }
        }
        Value::Array(a) => format!("[{} values]", a.len()),
        other => other.to_string(),
    }
}

fn summarize(moved: &Map<String, Value>) -> String {
    if moved.is_empty() {
        return "no declared KPI moved".into();
    }
    moved
        .iter()
        .map(|(k, v)| {
            format!(
                "{k} {} -> {}",
                fmt_value(&v["before"]),
                fmt_value(&v["after"])
            )
        })
        .collect::<Vec<_>>()
        .join("; ")
}
