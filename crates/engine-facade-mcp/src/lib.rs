//! The MCP message policy shared by both facade hosts, applied to the raw
//! bytes of each JSON-RPC message.
//!
//! A host never parses or re-serializes a message itself: the stdio CLI hands
//! each NDJSON line, and the Worker each HTTP body, to [`route`]. Only Rust's
//! serde_json ever decodes a client value, so the f64 bits of every argument
//! (negative zero, subnormals, integers above 2^53) and the scalar values of
//! every string are the same on both hosts.
//!
//! [`route`] answers every message outside the protocol's four requests
//! itself, with the same bytes on both hosts: malformed or unrepresentable
//! JSON, batches, notifications, unknown methods and invalid parameters.
//! The four protocol requests (`initialize`, `ping`, `tools/list`,
//! `tools/call`) are forwarded as one canonical message. On stdio rmcp serves
//! them; in the Durable Object [`Endpoint`] serves them with rmcp's own model
//! types, so the response bytes are rmcp's.

use engine_facade::{Facade, Outcome};
use rmcp::model::{
    CallToolRequestParams, CallToolResult, ErrorData, Implementation, InitializeRequestParams,
    InitializeResult, ListToolsResult, NumberOrString, ProtocolVersion, RequestId,
    ServerCapabilities, ServerJsonRpcMessage, ServerResult, Tool, ToolsCapability,
};
use std::collections::BTreeMap;

use serde_json::value::RawValue;
use serde_json::{json, Map, Value};

/// The largest message either host accepts, in bytes.
pub const MAX_MESSAGE: usize = 1 << 20;
pub const REQUEST_ID: &str = "chiselkit.dev/requestId";

pub fn mutation_key(
    facade: &Facade,
    name: &str,
    key: Option<&Value>,
) -> Result<Option<u64>, ErrorData> {
    let Some(key) = key else { return Ok(None) };
    if !facade.is_mutation(name) {
        return Ok(None);
    }
    key.as_u64()
        .filter(|id| (1..=9_007_199_254_740_991).contains(id))
        .map(Some)
        .ok_or_else(|| {
            ErrorData::invalid_params("request_id must be a positive safe integer", None)
        })
}

/// The protocol revision both hosts implement.
pub const PROTOCOL: ProtocolVersion = ProtocolVersion::V_2025_06_18;

/// The four requests a host serves.
#[derive(Debug, Clone, PartialEq)]
pub enum Request {
    Initialize,
    Ping,
    ListTools,
    /// `arguments` is the arguments object exactly as the client wrote it.
    CallTool {
        name: String,
        arguments: String,
    },
}

/// What a host does with one message.
#[derive(Debug, Clone, PartialEq)]
pub enum Route {
    /// Write this response; the request goes no further.
    Reply(String),
    /// A notification or a response: nothing to write.
    Silent,
    /// Serve this request. `canonical` is the message re-encoded by serde_json
    /// with only the operation key from `_meta`; stdio forwards this to rmcp.
    Serve {
        id: RequestId,
        request: Request,
        key: Option<Value>,
        canonical: String,
    },
}

/// The `initialize` result of both hosts.
pub fn server_info() -> InitializeResult {
    let mut capabilities = ServerCapabilities::default();
    capabilities.tools = Some(ToolsCapability::default());
    InitializeResult::new(capabilities)
        .with_protocol_version(PROTOCOL)
        .with_server_info(Implementation::new(
            "chiselkit-facade",
            env!("CARGO_PKG_VERSION"),
        ))
}

/// The `tools/list` entries of a facade as rmcp tools.
pub fn tools(facade: &Facade) -> Vec<Tool> {
    serde_json::from_value(facade.tools().clone()).expect("facade tools are MCP tools")
}

/// A write whose result is over [`engine_facade::MAX_RESULT`] bytes: its
/// transaction is applied to the facade but must not commit, so the host
/// discards the facade.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ResultTooLarge(pub usize);

impl ResultTooLarge {
    /// The typed refusal: `{"code":"ResultTooLarge","message":...}`.
    pub fn to_json(self) -> String {
        json!({
            "code": "ResultTooLarge",
            "message": format!(
                "the write's result would be {} bytes, over the {}-byte bound; nothing was committed",
                self.0,
                engine_facade::MAX_RESULT
            ),
        })
        .to_string()
    }
}

/// A `tools/call` through the facade, given the client's arguments text: a
/// result, the unknown-tool error, or `-32602` for an argument literal that
/// denotes no value of its parameter's type. A write whose result is too
/// large is an internal error carrying the typed refusal.
pub fn call_tool(
    facade: &mut Facade,
    name: &str,
    arguments: &str,
    clock_ms: i64,
    seed: u64,
) -> Result<CallToolResult, ErrorData> {
    call_bounded(facade, name, arguments, clock_ms, seed).unwrap_or_else(|too_large| {
        Err(ErrorData::internal_error(
            "ResultTooLarge",
            serde_json::from_str(&too_large.to_json()).ok(),
        ))
    })
}

/// [`call_tool`], with a too-large write result apart.
fn call_bounded(
    facade: &mut Facade,
    name: &str,
    arguments: &str,
    clock_ms: i64,
    seed: u64,
) -> Result<Result<CallToolResult, ErrorData>, ResultTooLarge> {
    Ok(match facade.call_text(name, arguments, clock_ms, seed) {
        Outcome::ResultTooLarge(size) => return Err(ResultTooLarge(size)),
        Outcome::UnknownTool => Err(ErrorData::invalid_params(
            format!("Unknown tool: {name}"),
            None,
        )),
        Outcome::InvalidParams(detail) => Err(ErrorData::invalid_params(
            "invalid parameters for tools/call",
            Some(json!({"detail": detail})),
        )),
        Outcome::Result(result) => serde_json::from_value(result)
            .map_err(|e| ErrorData::internal_error(format!("invalid tool result: {e}"), None)),
    })
}

/// An error response. JSON-RPC 2.0 requires `"id":null` when the request's ID
/// cannot be determined.
fn reply(error: ErrorData, id: Option<RequestId>) -> Route {
    let text = match id {
        Some(id) => serde_json::to_string(&ServerJsonRpcMessage::error(error, Some(id))),
        None => serde_json::to_string(&error)
            .map(|e| format!(r#"{{"jsonrpc":"2.0","id":null,"error":{e}}}"#)),
    };
    Route::Reply(text.expect("serializable error"))
}

fn invalid_request(id: Option<RequestId>) -> Route {
    reply(ErrorData::invalid_request("Invalid request", None), id)
}

fn invalid_params(method: &str, detail: String, id: RequestId) -> Route {
    reply(
        ErrorData::invalid_params(
            format!("invalid parameters for {method}"),
            Some(json!({"detail": detail})),
        ),
        Some(id),
    )
}

fn request_id(value: &Value) -> Option<RequestId> {
    match value {
        Value::Number(n) => n.as_i64().map(NumberOrString::Number),
        Value::String(s) => Some(NumberOrString::String(s.as_str().into())),
        _ => None,
    }
}

/// The one member of a canonical `tools/call` message's `arguments`: the
/// client's arguments object as text, so a host that forwards the canonical
/// message through rmcp's decoder still hands the facade every number
/// literal as written.
pub const RAW_ARGUMENTS: &str = "chiselkit.arguments";

/// The client's arguments text from a canonical `tools/call` message's
/// decoded `arguments`.
pub fn canonical_arguments(arguments: Option<&Map<String, Value>>) -> String {
    arguments
        .and_then(|a| a.get(RAW_ARGUMENTS))
        .and_then(Value::as_str)
        .unwrap_or("{}")
        .to_string()
}

/// The text of `params.arguments` as the client wrote it (the last of any
/// duplicate keys, as serde_json decodes them).
fn raw_arguments(message: &[u8]) -> Option<String> {
    let top: BTreeMap<String, &RawValue> = serde_json::from_slice(message).ok()?;
    let params: BTreeMap<String, &RawValue> =
        serde_json::from_str(top.get("params")?.get()).ok()?;
    Some(params.get("arguments")?.get().to_owned())
}

/// Decides what a host does with one message's raw bytes (one NDJSON line
/// without its terminator, or one HTTP body).
pub fn route(message: &[u8]) -> Route {
    let message = message.strip_suffix(b"\r").unwrap_or(message);
    if message.len() > MAX_MESSAGE {
        return reply(ErrorData::invalid_request("Request too large", None), None);
    }
    if message.iter().all(u8::is_ascii_whitespace) {
        return Route::Silent;
    }
    let value: Value = match serde_json::from_slice(message) {
        Ok(value) => value,
        Err(error) => return unrepresentable(message, error.to_string()),
    };
    let Value::Object(mut object) = value else {
        return invalid_request(None);
    };
    let id = match object.get("id") {
        None => None,
        Some(raw) => match request_id(raw) {
            Some(id) => Some(id),
            None => return invalid_request(None),
        },
    };
    if object.get("jsonrpc") != Some(&json!("2.0")) {
        return invalid_request(id);
    }
    let method = match object.get("method") {
        Some(Value::String(method)) => method.clone(),
        None if id.is_some() && (object.contains_key("result") || object.contains_key("error")) => {
            return Route::Silent
        }
        _ => return invalid_request(id),
    };
    let Some(id) = id else {
        return Route::Silent;
    };
    let mut params = match object.remove("params") {
        None => Map::new(),
        Some(Value::Object(params)) => params,
        Some(_) => return invalid_params(&method, "params must be an object".into(), id),
    };
    let meta = params.remove("_meta");
    let key = meta
        .filter(|_| method == "tools/call")
        .and_then(|mut meta| meta.as_object_mut()?.remove(REQUEST_ID));
    let request = match method.as_str() {
        "initialize" => {
            match serde_json::from_value::<InitializeRequestParams>(Value::Object(params.clone())) {
                Ok(_) => Request::Initialize,
                Err(e) => return invalid_params(&method, e.to_string(), id),
            }
        }
        "ping" => Request::Ping,
        "tools/list" => Request::ListTools,
        "tools/call" => {
            if let Some(field) = ["arguments", "inputResponses", "requestState"]
                .into_iter()
                .find(|field| params.get(*field) == Some(&Value::Null))
            {
                return invalid_params(
                    &method,
                    format!("null value not allowed for field `{field}`"),
                    id,
                );
            }
            match serde_json::from_value::<CallToolRequestParams>(Value::Object(params.clone())) {
                Ok(call) => {
                    let arguments = match call.arguments {
                        Some(_) => raw_arguments(message).expect("decoded arguments have text"),
                        None => "{}".to_string(),
                    };
                    params.insert(
                        "arguments".into(),
                        json!({ RAW_ARGUMENTS: arguments.clone() }),
                    );
                    Request::CallTool {
                        name: call.name.into_owned(),
                        arguments,
                    }
                }
                Err(e) => return invalid_params(&method, e.to_string(), id),
            }
        }
        _ => {
            return reply(
                ErrorData::new(rmcp::model::ErrorCode::METHOD_NOT_FOUND, method, None),
                Some(id),
            )
        }
    };
    let mut canonical = Map::new();
    canonical.insert("jsonrpc".into(), json!("2.0"));
    canonical.insert(
        "id".into(),
        serde_json::to_value(&id).expect("serializable id"),
    );
    canonical.insert("method".into(), json!(method));
    if let Some(key) = &key {
        params.insert("_meta".into(), json!({(REQUEST_ID): key}));
    }
    if !params.is_empty() {
        canonical.insert("params".into(), Value::Object(params));
    }
    let canonical = Value::Object(canonical).to_string();
    Route::Serve {
        id,
        request,
        key,
        canonical,
    }
}

/// A message serde_json cannot decode. Syntactically valid JSON that holds
/// something Rust cannot represent (a lone surrogate, a number beyond f64,
/// nesting beyond 128 levels) is answered under its own ID; anything else is
/// a parse error.
fn unrepresentable(message: &[u8], detail: String) -> Route {
    let Some(top) = scan::top_level(message) else {
        return reply(ErrorData::parse_error("Parse error", None), None);
    };
    let Some(members) = top else {
        return invalid_request(None);
    };
    let decode = |raw: Option<&[u8]>| raw.and_then(|r| serde_json::from_slice::<Value>(r).ok());
    let id = match members.id {
        None => None,
        Some(raw) => match decode(Some(raw)).as_ref().and_then(request_id) {
            Some(id) => Some(id),
            None => return invalid_request(None),
        },
    };
    let method = decode(members.method).and_then(|m| m.as_str().map(str::to_string));
    match (id, method) {
        (None, Some(_)) => Route::Silent,
        (Some(id), Some(method)) => invalid_params(&method, detail, id),
        (id, None) => invalid_request(id),
    }
}

mod host;
mod scan;

pub use host::{HostConfig, HostInputs, Migrate};

pub trait CallHost {
    type Error;
    fn lookup(&self, key: u64) -> Result<Option<String>, Self::Error>;
    fn edit_inputs(&self) -> Result<(i64, u64), Self::Error>;
    fn applied(&self, key: u64, result: &str);
    /// The error [`Endpoint::handle`] returns for a write whose result is too
    /// large; the host must discard the facade, whose state includes it.
    fn too_large(&self, refusal: ResultTooLarge) -> Self::Error;
}

fn keyed_reply(id: &RequestId, result: &str) -> String {
    let id = serde_json::to_string(id).expect("serializable id");
    format!(r#"{{"jsonrpc":"2.0","id":{id},"result":{result}}}"#)
}

/// The Durable Object's endpoint: [`route`], then the four protocol
/// requests served with rmcp's model types and rmcp's legacy result shaping.
pub struct Endpoint {
    facade: Facade,
    tools: Vec<Tool>,
}

impl Endpoint {
    pub fn new(facade: Facade) -> Self {
        let tools = tools(&facade);
        Endpoint { facade, tools }
    }

    pub fn facade(&self) -> &Facade {
        &self.facade
    }

    /// The response bytes for one message, or `None` when there is none.
    pub fn handle<H: CallHost>(
        &mut self,
        message: &[u8],
        host: &H,
    ) -> Result<Option<String>, H::Error> {
        let (id, request, key) = match route(message) {
            Route::Reply(text) => return Ok(Some(text)),
            Route::Silent => return Ok(None),
            Route::Serve {
                id, request, key, ..
            } => (id, request, key),
        };
        let mut applied_key = None;
        let result = match request {
            Request::Initialize => Ok(ServerResult::InitializeResult(server_info())),
            Request::Ping => Ok(ServerResult::empty(())),
            Request::ListTools => Ok(ServerResult::ListToolsResult(
                ListToolsResult::with_all_items(self.tools.clone()),
            )),
            Request::CallTool { name, arguments } => {
                match mutation_key(&self.facade, &name, key.as_ref()) {
                    Err(error) => Err(error),
                    Ok(key) => {
                        if let Some(key) = key {
                            if let Some(raw) = host.lookup(key)? {
                                return Ok(Some(keyed_reply(&id, &raw)));
                            }
                        }
                        let (clock_ms, seed) = host.edit_inputs()?;
                        let result =
                            match call_bounded(&mut self.facade, &name, &arguments, clock_ms, seed)
                            {
                                Ok(result) => result,
                                Err(too_large) => return Err(host.too_large(too_large)),
                            };
                        if result.as_ref().is_ok_and(|r| r.is_error != Some(true)) {
                            applied_key = key;
                        }
                        result.map(ServerResult::CallToolResult)
                    }
                }
            }
        };
        let message = match result {
            Ok(mut result) => {
                result.strip_result_type_for_legacy_peer();
                result.strip_cache_hints_for_legacy_peer();
                result.strip_non_object_output_for_legacy_peer();
                if let Some(key) = applied_key {
                    let raw = serde_json::to_string(&result).expect("serializable result");
                    host.applied(key, &raw);
                    return Ok(Some(keyed_reply(&id, &raw)));
                }
                ServerJsonRpcMessage::response(result, id)
            }
            Err(error) => ServerJsonRpcMessage::error(error, Some(id)),
        };
        Ok(Some(
            serde_json::to_string(&message).expect("serializable response"),
        ))
    }
}

#[cfg(test)]
mod tests;
