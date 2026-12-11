//! The declarative grammar of `app.facade.json`, checked without a workbook.
//!
//! Every accepted schema keyword is enforced by [`Prop::check`]; any other
//! keyword fails generation, so the validator is complete for the schemas it
//! admits.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::value::RawValue;
use serde_json::{Map, Value};

use std::cmp::Ordering;

use crate::exact::{self, Unread};
use crate::FacadeError;

pub(crate) const MIN_TOOLS: usize = 3;
pub(crate) const MAX_TOOLS: usize = 8;
pub(crate) const TRACE: &str = "trace_cell";

/// Names a domain tool may never take: the trace tool and the raw engine
/// operations, compared without case.
const RESERVED: &[&str] = &[
    TRACE,
    "trace_cell_possible",
    "set_cell",
    "set_cells",
    "get_cell",
    "get_cells",
    "cell_value",
    "cell_input",
    "set_user_input",
    "apply_batch",
    "apply_semantic_patch",
    "describe_model",
    "verify_integrity",
    "evaluate",
    "add_sheet",
    "load",
    "restore",
    "journal",
];

/// A write binding: a unique described parameter, or a member of a fixed
/// workbook-scoped name.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Binding {
    P { sheet_id: u32, label: String },
    N { name: String, row: u64, col: u64 },
}

/// A read binding: a described KPI.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct Kpi {
    pub sheet_id: u32,
    pub label: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Kind {
    Number,
    Integer,
    Boolean,
    String,
}

/// A read number: an integer parameter's exact integer, or a number
/// parameter's binary64.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum Num {
    Int(i128),
    Float(f64),
}

impl Num {
    fn read(kind: Kind, text: &str) -> Result<Num, Unread> {
        match kind {
            Kind::Integer => exact::integer(text).map(Num::Int),
            _ => exact::binary64(text).map(Num::Float),
        }
    }

    fn cmp(&self, other: &Num) -> Option<Ordering> {
        match (self, other) {
            (Num::Int(a), Num::Int(b)) => Some(a.cmp(b)),
            (Num::Float(a), Num::Float(b)) => a.partial_cmp(b),
            _ => None,
        }
    }
}

/// Why an argument was refused.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Refusal {
    /// The value does not satisfy the schema: an `isError` result.
    Schema(String),
    /// The literal denotes no value the host can keep: JSON-RPC `-32602`.
    Inexact(String),
}

/// One argument's closed schema.
#[derive(Debug, Clone)]
pub(crate) struct Prop {
    kind: Kind,
    minimum: Option<Num>,
    maximum: Option<Num>,
    exclusive_minimum: Option<Num>,
    exclusive_maximum: Option<Num>,
    choices: Option<Vec<Value>>,
    min_length: Option<u64>,
    max_length: Option<u64>,
}

/// One validated domain tool.
#[derive(Debug, Clone)]
pub(crate) struct ToolDef {
    pub name: String,
    pub title: Option<String>,
    pub description: String,
    pub schema: Value,
    pub props: BTreeMap<String, Prop>,
    pub required: BTreeSet<String>,
    /// Argument to binding, in argument order.
    pub writes: BTreeMap<String, Binding>,
    /// Output aliases, in alias order.
    pub outputs: Vec<String>,
}

impl ToolDef {
    pub fn is_read(&self) -> bool {
        self.writes.is_empty()
    }
}

/// The validated tools and the union of their KPI aliases.
#[derive(Debug, Clone)]
pub(crate) struct Spec {
    pub tools: Vec<ToolDef>,
    pub kpis: BTreeMap<String, Kpi>,
}

fn invalid(message: impl Into<String>) -> FacadeError {
    FacadeError::new("InvalidFacade", message)
}

fn undeclared(message: impl Into<String>) -> FacadeError {
    FacadeError::new("UndeclaredExtent", message)
}

fn identifier(name: &str, extra: &[char]) -> bool {
    let mut chars = name.chars();
    name.len() <= 64
        && chars.next().is_some_and(|c| c.is_ascii_alphabetic())
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || extra.contains(&c))
}

fn only_keys(object: &Map<String, Value>, allowed: &[&str], what: &str) -> Result<(), FacadeError> {
    match object.keys().find(|k| !allowed.contains(&k.as_str())) {
        Some(key) => Err(invalid(format!("{what}: unsupported member '{key}'"))),
        None => Ok(()),
    }
}

fn optional_text(
    object: &Map<String, Value>,
    key: &str,
    what: &str,
) -> Result<Option<String>, FacadeError> {
    match object.get(key) {
        None => Ok(None),
        Some(Value::String(s)) => Ok(Some(s.clone())),
        Some(_) => Err(invalid(format!("{what}: '{key}' must be a string"))),
    }
}

fn unread(text: &str, why: Unread) -> String {
    match why {
        Unread::NotNumber => format!("{text} is not a number"),
        Unread::NotInteger => format!("{text} is not an integer"),
        Unread::Inexact(why) => why,
    }
}

fn bound(
    object: &Map<String, Value>,
    key: &str,
    kind: Kind,
    what: &str,
) -> Result<Option<Num>, FacadeError> {
    match object.get(key) {
        None => Ok(None),
        Some(Value::Number(n)) => {
            let text = n.to_string();
            Num::read(kind, &text)
                .map(Some)
                .map_err(|why| invalid(format!("{what}: '{key}': {}", unread(&text, why))))
        }
        Some(_) => Err(invalid(format!("{what}: '{key}' must be a finite number"))),
    }
}

/// The canonical schema value of a numeric keyword or `enum` member written
/// as `text` for a parameter of type `kind` (`"integer"` or `"number"`):
/// an integer as a 64-bit integer, a number as an exact integer when it is
/// one, else as the binary64 (which prints as its shortest spelling).
pub(crate) fn canonical(kind: &str, text: &str) -> Result<Value, String> {
    let as_integer = |n: i128| {
        i64::try_from(n)
            .map(Value::from)
            .or_else(|_| u64::try_from(n).map(Value::from))
            .ok()
    };
    match kind {
        "integer" => exact::integer(text)
            .map_err(|why| unread(text, why))
            .and_then(|n| as_integer(n).ok_or_else(|| unread(text, Unread::NotNumber))),
        _ => {
            let x = exact::binary64(text).map_err(|why| unread(text, why))?;
            let integer = (x.fract() == 0.0 && !(x == 0.0 && x.is_sign_negative()))
                .then(|| exact::integer(&format!("{x:.0}")).ok())
                .flatten()
                .and_then(as_integer);
            Ok(integer.unwrap_or_else(|| {
                Value::Number(serde_json::Number::from_f64(x).expect("finite binary64"))
            }))
        }
    }
}

fn length(object: &Map<String, Value>, key: &str, what: &str) -> Result<Option<u64>, FacadeError> {
    match object.get(key) {
        None => Ok(None),
        Some(v) => v
            .as_u64()
            .map(Some)
            .ok_or_else(|| invalid(format!("{what}: '{key}' must be a nonnegative integer"))),
    }
}

impl Prop {
    pub(crate) fn parse(value: &Value, what: &str) -> Result<Prop, FacadeError> {
        let object = value
            .as_object()
            .ok_or_else(|| invalid(format!("{what}: a property schema is an object")))?;
        let kind = match object.get("type").and_then(Value::as_str) {
            Some("number") => Kind::Number,
            Some("integer") => Kind::Integer,
            Some("boolean") => Kind::Boolean,
            Some("string") => Kind::String,
            _ => {
                return Err(invalid(format!(
                    "{what}: 'type' must be one of number, integer, boolean or string"
                )))
            }
        };
        let numeric = matches!(kind, Kind::Number | Kind::Integer);
        let mut allowed = vec!["type", "description", "title", "enum"];
        if numeric {
            allowed.extend(["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"]);
        }
        if kind == Kind::String {
            allowed.extend(["minLength", "maxLength"]);
        }
        only_keys(object, &allowed, what)?;
        optional_text(object, "description", what)?;
        optional_text(object, "title", what)?;
        let prop = Prop {
            kind,
            minimum: bound(object, "minimum", kind, what)?,
            maximum: bound(object, "maximum", kind, what)?,
            exclusive_minimum: bound(object, "exclusiveMinimum", kind, what)?,
            exclusive_maximum: bound(object, "exclusiveMaximum", kind, what)?,
            choices: None,
            min_length: length(object, "minLength", what)?,
            max_length: length(object, "maxLength", what)?,
        };
        let lows = prop.minimum.iter().chain(&prop.exclusive_minimum);
        let crossed = lows.into_iter().any(|low| {
            prop.maximum
                .iter()
                .chain(&prop.exclusive_maximum)
                .any(|high| low.cmp(high) == Some(Ordering::Greater))
        });
        if crossed {
            return Err(invalid(format!(
                "{what}: the lower bound exceeds the upper bound"
            )));
        }
        if let (Some(a), Some(b)) = (prop.min_length, prop.max_length) {
            if a > b {
                return Err(invalid(format!("{what}: minLength exceeds maxLength")));
            }
        }
        let choices = match object.get("enum") {
            None => None,
            Some(Value::Array(items)) if !items.is_empty() => {
                let bare = Prop {
                    choices: None,
                    ..prop.clone()
                };
                let mut seen: Vec<Read> = Vec::new();
                for item in items {
                    let read = match bare.read(&item.to_string()) {
                        Ok(read) => read,
                        Err(Refusal::Schema(why) | Refusal::Inexact(why)) => {
                            return Err(invalid(format!(
                                "{what}: enum member {item} is invalid: {why}"
                            )))
                        }
                    };
                    if seen.contains(&read) {
                        return Err(invalid(format!("{what}: duplicate enum member {item}")));
                    }
                    seen.push(read);
                }
                Some(items.clone())
            }
            Some(_) => return Err(invalid(format!("{what}: 'enum' must be a nonempty array"))),
        };
        Ok(Prop { choices, ..prop })
    }

    /// Reads one argument (its JSON text as the client wrote it) against
    /// this schema, without its `enum`.
    fn read(&self, text: &str) -> Result<Read, Refusal> {
        let schema = |why: &str| Refusal::Schema(why.to_string());
        match self.kind {
            Kind::Number | Kind::Integer => {
                let x = Num::read(self.kind, text).map_err(|why| match why {
                    Unread::NotNumber => schema("expected a number"),
                    Unread::NotInteger => schema("expected an integer"),
                    Unread::Inexact(why) => Refusal::Inexact(why),
                })?;
                let is = |bound: &Option<Num>, order: &[Ordering]| {
                    bound
                        .as_ref()
                        .is_some_and(|b| x.cmp(b).is_some_and(|o| order.contains(&o)))
                };
                if is(&self.minimum, &[Ordering::Less])
                    || is(&self.exclusive_minimum, &[Ordering::Less, Ordering::Equal])
                {
                    return Err(schema("below the minimum"));
                }
                if is(&self.maximum, &[Ordering::Greater])
                    || is(
                        &self.exclusive_maximum,
                        &[Ordering::Greater, Ordering::Equal],
                    )
                {
                    return Err(schema("above the maximum"));
                }
                Ok(Read::Num(x, exact::negative_zero(text)))
            }
            Kind::Boolean | Kind::String => {
                let value: Value =
                    serde_json::from_str(text).map_err(|_| schema("expected a JSON value"))?;
                match (self.kind, &value) {
                    (Kind::Boolean, Value::Bool(_)) => {}
                    (Kind::Boolean, _) => return Err(schema("expected a boolean")),
                    (_, Value::String(s)) => {
                        let n = s.chars().count() as u64;
                        if self.min_length.is_some_and(|m| n < m)
                            || self.max_length.is_some_and(|m| n > m)
                        {
                            return Err(schema("string length out of range"));
                        }
                    }
                    _ => return Err(schema("expected a string")),
                }
                Ok(Read::Value(value))
            }
        }
    }

    /// Checks one argument (its JSON text as the client wrote it) against
    /// this schema, and returns its verbatim M2 input. Text is always quoted,
    /// so no argument can author a formula.
    pub(crate) fn check(&self, text: &str) -> Result<String, Refusal> {
        let read = self.read(text)?;
        if let Some(choices) = &self.choices {
            if !choices
                .iter()
                .any(|c| self.read(&c.to_string()).is_ok_and(|c| c == read))
            {
                return Err(Refusal::Schema("not one of the allowed values".into()));
            }
        }
        Ok(match read {
            Read::Num(Num::Int(_), true) => "-0".to_string(),
            Read::Num(Num::Int(n), false) => n.to_string(),
            Read::Num(Num::Float(x), _) => format!("{x}"),
            Read::Value(Value::Bool(b)) => if b { "TRUE" } else { "FALSE" }.to_string(),
            Read::Value(Value::String(s)) => format!("'{s}"),
            Read::Value(_) => unreachable!("only booleans and strings are read as values"),
        })
    }
}

/// A read argument: a number (with whether it was spelled as negative zero),
/// or a boolean or string.
#[derive(Debug, Clone)]
enum Read {
    Num(Num, bool),
    Value(Value),
}

impl PartialEq for Read {
    fn eq(&self, other: &Read) -> bool {
        match (self, other) {
            (Read::Num(a, _), Read::Num(b, _)) => a.cmp(b) == Some(Ordering::Equal),
            (Read::Value(a), Read::Value(b)) => a == b,
            _ => false,
        }
    }
}

fn parse_write(arg: &str, value: &Value, tool: &str) -> Result<Binding, FacadeError> {
    let what = format!("{tool}.writes.{arg}");
    let items = value
        .as_array()
        .ok_or_else(|| invalid(format!("{what}: a binding is a JSON array")))?;
    match items.first().and_then(Value::as_str) {
        Some("t") => Err(undeclared(format!(
            "{what}: an inferred table column is descriptive and grants no write; install a fixed \
             named range in the workbook schema and bind [\"n\",name,row_offset,col_offset]"
        ))),
        Some("k") => Err(undeclared(format!(
            "{what}: a described KPI is a read binding and grants no write"
        ))),
        Some("p") => match (
            items.len(),
            items.get(1).and_then(Value::as_u64),
            items.get(2).and_then(Value::as_str),
        ) {
            (3, Some(sheet_id), Some(label)) if sheet_id <= u32::MAX as u64 => Ok(Binding::P {
                sheet_id: sheet_id as u32,
                label: label.to_string(),
            }),
            _ => Err(invalid(format!(
                "{what}: expected [\"p\",stable_sheet_id,label]"
            ))),
        },
        Some("n") => {
            let (4, Some(name)) = (items.len(), items.get(1).and_then(Value::as_str)) else {
                return Err(invalid(format!(
                    "{what}: expected [\"n\",name,row_offset,col_offset]"
                )));
            };
            let offset = |i: usize| match &items[i] {
                Value::Number(n) if n.is_u64() => Ok(n.as_u64().unwrap_or_default()),
                Value::Number(n) if n.is_i64() => Err(undeclared(format!(
                    "{what}: a negative offset is outside the name"
                ))),
                _ => Err(invalid(format!("{what}: offsets are integers"))),
            };
            Ok(Binding::N {
                name: name.to_string(),
                row: offset(2)?,
                col: offset(3)?,
            })
        }
        _ => Err(invalid(format!("{what}: unknown binding kind"))),
    }
}

fn parse_kpi(alias: &str, value: &Value, tool: &str) -> Result<Kpi, FacadeError> {
    let what = format!("{tool}.outputs.{alias}");
    let items = value
        .as_array()
        .ok_or_else(|| invalid(format!("{what}: a binding is a JSON array")))?;
    match (
        items.len(),
        items.first().and_then(Value::as_str),
        items.get(1).and_then(Value::as_u64),
        items.get(2).and_then(Value::as_str),
    ) {
        (3, Some("k"), Some(sheet_id), Some(label)) if sheet_id <= u32::MAX as u64 => Ok(Kpi {
            sheet_id: sheet_id as u32,
            label: label.to_string(),
        }),
        _ => Err(invalid(format!(
            "{what}: an output is a described KPI [\"k\",stable_sheet_id,label]"
        ))),
    }
}

fn parse_schema(
    value: &Value,
    tool: &str,
) -> Result<(BTreeMap<String, Prop>, BTreeSet<String>), FacadeError> {
    let what = format!("{tool}.inputSchema");
    let object = value
        .as_object()
        .ok_or_else(|| invalid(format!("{what}: must be an object")))?;
    only_keys(
        object,
        &[
            "type",
            "properties",
            "required",
            "additionalProperties",
            "$schema",
            "title",
            "description",
        ],
        &what,
    )?;
    optional_text(object, "$schema", &what)?;
    optional_text(object, "title", &what)?;
    optional_text(object, "description", &what)?;
    if object.get("type").and_then(Value::as_str) != Some("object") {
        return Err(invalid(format!("{what}: 'type' must be \"object\"")));
    }
    if object.get("additionalProperties") != Some(&Value::Bool(false)) {
        return Err(invalid(format!(
            "{what}: the schema must be closed (additionalProperties false)"
        )));
    }
    let mut props = BTreeMap::new();
    match object.get("properties") {
        Some(Value::Object(map)) => {
            for (name, schema) in map {
                if !identifier(name, &[]) {
                    return Err(invalid(format!(
                        "{what}: '{name}' is not an argument identifier"
                    )));
                }
                props.insert(
                    name.clone(),
                    Prop::parse(schema, &format!("{what}.{name}"))?,
                );
            }
        }
        _ => return Err(invalid(format!("{what}: 'properties' must be an object"))),
    }
    let mut required = BTreeSet::new();
    match object.get("required") {
        None => {}
        Some(Value::Array(items)) => {
            for item in items {
                let name = item
                    .as_str()
                    .ok_or_else(|| invalid(format!("{what}: 'required' lists names")))?;
                if !props.contains_key(name) || !required.insert(name.to_string()) {
                    return Err(invalid(format!(
                        "{what}: required '{name}' is undeclared or repeated"
                    )));
                }
            }
        }
        Some(_) => return Err(invalid(format!("{what}: 'required' must be an array"))),
    }
    Ok((props, required))
}

fn parse_tool(value: &Value) -> Result<(ToolDef, Vec<(String, Kpi)>), FacadeError> {
    let object = value
        .as_object()
        .ok_or_else(|| invalid("a tool is an object"))?;
    let name = object
        .get("name")
        .and_then(Value::as_str)
        .ok_or_else(|| invalid("a tool needs a string 'name'"))?
        .to_string();
    if !identifier(&name, &['-']) {
        return Err(invalid(format!("'{name}' is not a tool name")));
    }
    if RESERVED.iter().any(|r| r.eq_ignore_ascii_case(&name)) {
        return Err(invalid(format!("'{name}' is reserved")));
    }
    only_keys(
        object,
        &[
            "name",
            "title",
            "description",
            "inputSchema",
            "writes",
            "outputs",
        ],
        &name,
    )?;
    let description = match object.get("description") {
        Some(Value::String(s)) if !s.trim().is_empty() => s.clone(),
        _ => {
            return Err(invalid(format!(
                "{name}: a nonempty 'description' is required"
            )))
        }
    };
    let title = optional_text(object, "title", &name)?;
    let schema = object
        .get("inputSchema")
        .ok_or_else(|| invalid(format!("{name}: 'inputSchema' is required")))?;
    let (props, required) = parse_schema(schema, &name)?;
    let writes_json = object
        .get("writes")
        .and_then(Value::as_object)
        .ok_or_else(|| invalid(format!("{name}: 'writes' must be an object")))?;
    let mut writes = BTreeMap::new();
    for (arg, binding) in writes_json {
        writes.insert(arg.clone(), parse_write(arg, binding, &name)?);
    }
    if writes.keys().ne(props.keys()) {
        return Err(invalid(format!(
            "{name}: every argument must have exactly one write binding, and every binding an argument"
        )));
    }
    let outputs_json = object
        .get("outputs")
        .and_then(Value::as_object)
        .filter(|o| !o.is_empty())
        .ok_or_else(|| invalid(format!("{name}: 'outputs' must be a nonempty object")))?;
    let mut outputs = Vec::new();
    for (alias, binding) in outputs_json {
        if !identifier(alias, &[]) {
            return Err(invalid(format!("{name}: '{alias}' is not an output alias")));
        }
        outputs.push((alias.clone(), parse_kpi(alias, binding, &name)?));
    }
    outputs.sort();
    let tool = ToolDef {
        name,
        title,
        description,
        schema: schema.clone(),
        props,
        required,
        writes,
        outputs: outputs.iter().map(|(a, _)| a.clone()).collect(),
    };
    Ok((tool, outputs))
}

/// Parses and checks the complete declarative grammar, without a workbook.
pub(crate) fn parse(tools: &[Value]) -> Result<Spec, FacadeError> {
    if !(MIN_TOOLS..=MAX_TOOLS).contains(&tools.len()) {
        return Err(invalid(format!(
            "a facade declares {MIN_TOOLS} to {MAX_TOOLS} domain tools, not {}",
            tools.len()
        )));
    }
    let mut spec = Spec {
        tools: Vec::new(),
        kpis: BTreeMap::new(),
    };
    let mut names = BTreeSet::new();
    for value in tools {
        let (tool, outputs) = parse_tool(value)?;
        if !names.insert(tool.name.to_ascii_lowercase()) {
            return Err(invalid(format!("duplicate tool '{}'", tool.name)));
        }
        for (alias, kpi) in outputs {
            match spec.kpis.get(&alias) {
                Some(existing) if *existing != kpi => {
                    return Err(invalid(format!(
                        "output alias '{alias}' names two different KPIs"
                    )))
                }
                _ => {
                    spec.kpis.insert(alias, kpi);
                }
            }
        }
        spec.tools.push(tool);
    }
    Ok(spec)
}

/// The top level of `app.facade.json`: `{"tools":[...]}`.
pub(crate) fn tools_of(document: &Value) -> Result<&[Value], FacadeError> {
    let object = document
        .as_object()
        .ok_or_else(|| invalid("app.facade.json is one JSON object"))?;
    only_keys(object, &["tools", "$schema"], "app.facade.json")?;
    object
        .get("tools")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .ok_or_else(|| invalid("app.facade.json needs a 'tools' array"))
}

const NUMERIC_KEYWORDS: [&str; 4] = ["minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"];

/// Replaces every numeric bound and `enum` member of an `integer` or `number`
/// parameter in `tools` (decoded from `facade_json`) with its [`canonical`]
/// value, read from the literal as written; refuses a literal that denotes
/// no value of its parameter's type. Shapes the grammar refuses are left for
/// [`parse`].
pub(crate) fn canonical_tools(facade_json: &str, tools: &mut [Value]) -> Result<(), FacadeError> {
    type Raw<'a> = BTreeMap<String, &'a RawValue>;
    fn object<'a>(raw: Option<&&'a RawValue>) -> Option<Raw<'a>> {
        serde_json::from_str(raw?.get()).ok()
    }
    let Some(top) = serde_json::from_str::<Raw>(facade_json).ok() else {
        return Ok(());
    };
    let Some(raw_tools) = top
        .get("tools")
        .and_then(|t| serde_json::from_str::<Vec<&RawValue>>(t.get()).ok())
    else {
        return Ok(());
    };
    for (tool, raw) in tools.iter_mut().zip(raw_tools) {
        let name = tool
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("?")
            .to_string();
        let raw_props = object(Some(&raw))
            .and_then(|t| object(t.get("inputSchema")))
            .and_then(|s| object(s.get("properties")));
        let props = tool
            .get_mut("inputSchema")
            .and_then(|s| s.get_mut("properties"))
            .and_then(Value::as_object_mut);
        let (Some(raw_props), Some(props)) = (raw_props, props) else {
            continue;
        };
        for (arg, raw_prop) in &raw_props {
            let (Some(raw_prop), Some(Value::Object(prop))) =
                (object(Some(raw_prop)), props.get_mut(arg))
            else {
                continue;
            };
            let kind = match prop.get("type").and_then(Value::as_str) {
                Some(kind @ ("integer" | "number")) => kind.to_string(),
                _ => continue,
            };
            let what = format!("{name}.inputSchema.properties.{arg}");
            let literal = |raw: &RawValue| {
                let text = raw.get();
                text.starts_with(|c: char| c == '-' || c.is_ascii_digit())
                    .then(|| text.to_string())
            };
            for key in NUMERIC_KEYWORDS {
                if let Some(text) = raw_prop.get(key).and_then(|r| literal(r)) {
                    let value = canonical(&kind, &text)
                        .map_err(|why| invalid(format!("{what}: '{key}': {why}")))?;
                    prop.insert(key.to_string(), value);
                }
            }
            let raw_members = raw_prop
                .get("enum")
                .and_then(|e| serde_json::from_str::<Vec<&RawValue>>(e.get()).ok());
            if let (Some(raw_members), Some(Value::Array(members))) =
                (raw_members, prop.get_mut("enum"))
            {
                for (member, raw) in members.iter_mut().zip(raw_members) {
                    if let Some(text) = literal(raw) {
                        *member = canonical(&kind, &text)
                            .map_err(|why| invalid(format!("{what}: enum member {text}: {why}")))?;
                    }
                }
            }
        }
    }
    Ok(())
}
