//! The declarative grammar of `app.facade.json`, checked without a workbook.
//!
//! Every accepted schema keyword is enforced by [`Prop::check`]; any other
//! keyword fails generation, so the validator is complete for the schemas it
//! admits.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::{Map, Value};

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

/// One argument's closed schema.
#[derive(Debug, Clone)]
pub(crate) struct Prop {
    kind: Kind,
    minimum: Option<f64>,
    maximum: Option<f64>,
    exclusive_minimum: Option<f64>,
    exclusive_maximum: Option<f64>,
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

fn finite(object: &Map<String, Value>, key: &str, what: &str) -> Result<Option<f64>, FacadeError> {
    match object.get(key) {
        None => Ok(None),
        Some(v) => v
            .as_f64()
            .filter(|x| x.is_finite())
            .map(Some)
            .ok_or_else(|| invalid(format!("{what}: '{key}' must be a finite number"))),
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
    fn parse(value: &Value, what: &str) -> Result<Prop, FacadeError> {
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
            minimum: finite(object, "minimum", what)?,
            maximum: finite(object, "maximum", what)?,
            exclusive_minimum: finite(object, "exclusiveMinimum", what)?,
            exclusive_maximum: finite(object, "exclusiveMaximum", what)?,
            choices: None,
            min_length: length(object, "minLength", what)?,
            max_length: length(object, "maxLength", what)?,
        };
        let low = prop
            .minimum
            .into_iter()
            .chain(prop.exclusive_minimum)
            .fold(f64::NEG_INFINITY, f64::max);
        let high = prop
            .maximum
            .into_iter()
            .chain(prop.exclusive_maximum)
            .fold(f64::INFINITY, f64::min);
        if low > high {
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
                let mut seen: Vec<&Value> = Vec::new();
                for item in items {
                    let bare = Prop {
                        choices: None,
                        ..prop.clone()
                    };
                    if let Err(why) = bare.check(item) {
                        return Err(invalid(format!(
                            "{what}: enum member {item} is invalid: {why}"
                        )));
                    }
                    if seen.iter().any(|s| same(s, item)) {
                        return Err(invalid(format!("{what}: duplicate enum member {item}")));
                    }
                    seen.push(item);
                }
                Some(items.clone())
            }
            Some(_) => return Err(invalid(format!("{what}: 'enum' must be a nonempty array"))),
        };
        Ok(Prop { choices, ..prop })
    }

    /// Checks one argument value against this schema.
    pub fn check(&self, value: &Value) -> Result<(), String> {
        match self.kind {
            Kind::Number | Kind::Integer => {
                let x = value
                    .as_f64()
                    .filter(|_| value.is_number())
                    .ok_or("expected a number")?;
                if self.kind == Kind::Integer
                    && !(value.is_i64() || value.is_u64() || x.fract() == 0.0)
                {
                    return Err("expected an integer".into());
                }
                if self.minimum.is_some_and(|m| x < m)
                    || self.exclusive_minimum.is_some_and(|m| x <= m)
                {
                    return Err("below the minimum".into());
                }
                if self.maximum.is_some_and(|m| x > m)
                    || self.exclusive_maximum.is_some_and(|m| x >= m)
                {
                    return Err("above the maximum".into());
                }
            }
            Kind::Boolean => {
                value.as_bool().ok_or("expected a boolean")?;
            }
            Kind::String => {
                let s = value.as_str().ok_or("expected a string")?;
                let n = s.chars().count() as u64;
                if self.min_length.is_some_and(|m| n < m) || self.max_length.is_some_and(|m| n > m)
                {
                    return Err("string length out of range".into());
                }
            }
        }
        match &self.choices {
            Some(choices) if !choices.iter().any(|c| same(c, value)) => {
                Err("not one of the allowed values".into())
            }
            _ => Ok(()),
        }
    }

    /// The verbatim M2 input for a checked value. Text is always quoted, so
    /// no argument can author a formula.
    pub fn input(&self, value: &Value) -> String {
        match (self.kind, value) {
            (Kind::Boolean, Value::Bool(b)) => if *b { "TRUE" } else { "FALSE" }.to_string(),
            (Kind::String, Value::String(s)) => format!("'{s}"),
            (_, Value::Number(n)) => match (n.as_i64(), n.as_u64()) {
                (Some(i), _) => i.to_string(),
                (_, Some(u)) => u.to_string(),
                _ => format!("{}", n.as_f64().unwrap_or(f64::NAN)),
            },
            _ => unreachable!("input of an unchecked value"),
        }
    }
}

/// JSON equality with numbers compared by value.
fn same(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => x.as_f64() == y.as_f64(),
        _ => a == b,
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
