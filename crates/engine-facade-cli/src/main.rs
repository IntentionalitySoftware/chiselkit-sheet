//! `engine-facade-cli generate` writes a bundle or refuses with a typed JSON
//! error; `engine-facade-cli stdio` serves one bundle as an rmcp MCP server over
//! NDJSON stdio. The server knows only the generated handler: `tools/list` and
//! `tools/call`, dispatched by [`Facade::call`].
//!
//! Every stdin line first goes through [`engine_facade_mcp::route`], the policy
//! the Worker applies to each HTTP body: it answers malformed, unrepresentable
//! and non-protocol messages itself, and hands rmcp only the canonical text of
//! the four protocol requests. rmcp runs without a forced handshake
//! ([`rmcp::service::serve_directly`]), as each stateless HTTP request does.

mod journal;

use std::borrow::Cow;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use engine_facade::{Facade, FacadeError};
use engine_facade_mcp::{mutation_key, Route, MAX_MESSAGE, PROTOCOL, REQUEST_ID};
use journal::Journal;
use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ErrorData, ListToolsResult,
    PaginatedRequestParams, ProtocolVersion, ServerConfig, Tool,
};
use rmcp::service::RequestContext;
use rmcp::{RoleServer, ServerHandler};
use serde::Deserialize;
use serde_json::Value;
use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncWriteExt, BufReader};

const USAGE: &str = "usage: engine-facade-cli generate --book <book.json> --facade <app.facade.json> --out <bundle.json> --budget <tokens>\n       engine-facade-cli stdio --bundle <bundle.json> [--host <host.json>] [--journal <journal.jsonl>]";
const RETRY_GUIDANCE: &str = "Optional request_id: set tools/call.params._meta[\"chiselkit.dev/requestId\"] to a positive safe integer unique to this operation within the workbook. Retry the same operation with the same key, not merely the same JSON-RPC id. Without a key, each successful call writes again. Use --journal to retain receipts across stdio restarts.";

/// Trusted host inputs. A missing `load` or `edit` uses the real clock and fresh entropy.
#[derive(Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
struct HostConfig {
    load: Option<HostInputs>,
    edit: Option<HostInputs>,
    #[serde(default)]
    #[allow(dead_code)]
    audit: bool,
}

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(deny_unknown_fields)]
struct HostInputs {
    clock_ms: i64,
    seed: u64,
}

fn live(inputs: Option<HostInputs>) -> HostInputs {
    inputs.unwrap_or_else(|| {
        let clock_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as i64)
            .unwrap_or_default();
        let mut bytes = [0u8; 8];
        let _ = getrandom::fill(&mut bytes);
        HostInputs {
            clock_ms,
            seed: u64::from_le_bytes(bytes) >> 1,
        }
    })
}

fn flags(args: &[String], known: &[&str]) -> Result<Vec<Option<String>>, String> {
    let mut values = vec![None; known.len()];
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let i = known
            .iter()
            .position(|k| k == flag)
            .ok_or_else(|| format!("unknown argument {flag}"))?;
        let value = it.next().ok_or_else(|| format!("{flag} needs a value"))?;
        if values[i].replace(value.clone()).is_some() {
            return Err(format!("{flag} given twice"));
        }
    }
    Ok(values)
}

fn read(path: &Path) -> Result<String, String> {
    std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))
}

/// Writes the bundle atomically, so a refusal never leaves an artifact.
fn generate(args: &[String]) -> Result<(), FacadeError> {
    let usage = |m: String| FacadeError {
        code: "Usage",
        message: format!("{m}\n{USAGE}"),
    };
    let v = flags(args, &["--book", "--facade", "--out", "--budget"]).map_err(usage)?;
    let [Some(book), Some(facade), Some(out), Some(budget)] = &v[..] else {
        return Err(usage(
            "generate needs --book, --facade, --out and --budget".into(),
        ));
    };
    let budget: usize = budget
        .parse()
        .map_err(|e| usage(format!("--budget: {e}")))?;
    let io = |m: String| FacadeError {
        code: "Io",
        message: m,
    };
    let bundle = engine_facade::generate(
        &read(Path::new(book)).map_err(io)?,
        &read(Path::new(facade)).map_err(io)?,
        budget,
    )?;
    let out = PathBuf::from(out);
    let partial = out.with_extension("partial");
    std::fs::write(&partial, bundle)
        .and_then(|_| std::fs::rename(&partial, &out))
        .map_err(|e| {
            let _ = std::fs::remove_file(&partial);
            io(format!("{}: {e}", out.display()))
        })
}

struct State {
    facade: Facade,
    journal: Journal,
}

#[derive(Clone, Copy)]
struct Trace(bool);

impl Trace {
    fn event(self, action: &str, rid: u64, tx: u64) {
        if self.0 {
            let line =
                format!("M7 {{\"action\":\"{action}\",\"state\":{{\"rid\":{rid},\"tx\":{tx}}}}}\n");
            let mut log = io::stderr().lock();
            let _ = log.write_all(line.as_bytes());
            let _ = log.flush();
        }
    }
}

struct Server {
    tools: Vec<Tool>,
    edit: Option<HostInputs>,
    trace: Trace,
    state: Mutex<Option<State>>,
}

impl Server {
    fn dispatch(
        &self,
        name: &str,
        arguments: Value,
        key: Option<&Value>,
    ) -> Result<CallToolResult, ErrorData> {
        let stopped = || ErrorData::internal_error("journal unavailable; restart stdio", None);
        let mut slot = self.state.lock().map_err(|_| stopped())?;
        let State { facade, journal } = slot.as_mut().ok_or_else(stopped)?;
        let rid = mutation_key(facade, name, key)?;
        if let Some(id) = rid {
            if let Some((tx, bytes)) = journal.lookup(id) {
                let result = serde_json::from_str(bytes).map_err(|e| {
                    ErrorData::internal_error(format!("invalid receipt: {e}"), None)
                })?;
                self.trace.event("Reuse", id, tx);
                self.trace.event("Ack", id, tx);
                return Ok(result);
            }
        }
        let host = live(self.edit);
        let before = facade.tx();
        let reply =
            engine_facade_mcp::call_tool(facade, name, &arguments, host.clock_ms, host.seed);
        let tx = facade.tx();
        if tx == before {
            return reply;
        }
        if let Some(id) = rid {
            self.trace.event("Apply", id, tx);
        }
        let result = match reply {
            Ok(result) if result.is_error != Some(true) => result,
            failed => {
                *slot = None;
                return failed;
            }
        };
        if let Err(e) = journal.append(
            &facade.journal()[before as usize],
            rid.map(|id| (id, &result)),
        ) {
            *slot = None;
            return Err(ErrorData::internal_error(
                format!("journal write failed: {e}"),
                None,
            ));
        }
        if let Some(id) = rid {
            self.trace.event("JournalAppend", id, tx);
            self.trace.event("Ack", id, tx);
        }
        Ok(result)
    }
}

impl ServerHandler for Server {
    fn get_info(&self) -> ServerConfig {
        engine_facade_mcp::server_info()
    }

    fn supported_protocol_versions(&self) -> Cow<'static, [ProtocolVersion]> {
        Cow::Owned(vec![PROTOCOL])
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        Ok(ListToolsResult::with_all_items(self.tools.clone()))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let arguments = Value::Object(request.arguments.unwrap_or_default());
        self.dispatch(&request.name, arguments, context.meta.get(REQUEST_ID))
            .map(CallToolResponse::from)
    }
}

fn serve_setup(args: &[String]) -> Result<Server, String> {
    let v = flags(args, &["--bundle", "--host", "--journal"])?;
    let [Some(bundle), host, journal] = &v[..] else {
        return Err("stdio needs --bundle".into());
    };
    let bundle = read(Path::new(bundle))?;
    let host: HostConfig = match host {
        Some(path) => {
            serde_json::from_str(&read(Path::new(path))?).map_err(|e| format!("{path}: {e}"))?
        }
        None => HostConfig::default(),
    };
    let trace = Trace(std::env::var("M7_TRACE").as_deref() == Ok("1"));
    let (mut journal, recorded) = match journal {
        Some(path) => Journal::open(Path::new(path)).map_err(|e| format!("{path}: {e}"))?,
        None => (Journal::default(), Vec::new()),
    };
    let facade = if recorded.is_empty() {
        let load = live(host.load);
        Facade::load(&bundle, load.clock_ms, load.seed)
    } else {
        Facade::restore(&bundle, &recorded)
    }
    .map_err(|e| e.to_json())?;
    if recorded.is_empty() {
        trace.event("LoadApply", 0, facade.tx());
        journal
            .append(&facade.journal()[0], None)
            .map_err(|e| e.to_string())?;
        trace.event("LoadAppend", 0, facade.tx());
    } else {
        trace.event("Restart", 0, facade.tx());
    }
    let tools = engine_facade_mcp::tools(&facade);
    Ok(Server {
        tools,
        edit: host.edit,
        trace,
        state: Mutex::new(Some(State { facade, journal })),
    })
}

/// Reads one line of at most `MAX_MESSAGE + 1` bytes, discarding the rest of a
/// longer line; `None` at end of input.
async fn read_line<R: AsyncBufRead + Unpin>(
    reader: &mut R,
    line: &mut Vec<u8>,
) -> std::io::Result<Option<()>> {
    line.clear();
    loop {
        let chunk = reader.fill_buf().await?;
        if chunk.is_empty() {
            return Ok((!line.is_empty()).then_some(()));
        }
        let (take, done) = match chunk.iter().position(|b| *b == b'\n') {
            Some(end) => (end, true),
            None => (chunk.len(), false),
        };
        let room = (MAX_MESSAGE + 1).saturating_sub(line.len());
        line.extend_from_slice(&chunk[..take.min(room)]);
        reader.consume(take + usize::from(done));
        if done {
            return Ok(Some(()));
        }
    }
}

/// Serves MCP over stdio: the shared routing policy in front of rmcp.
async fn serve(server: Server) -> ExitCode {
    let (rmcp_side, shim_side) = tokio::io::duplex(MAX_MESSAGE * 2);
    let service = rmcp::service::serve_directly(server, tokio::io::split(rmcp_side), None);
    let (from_rmcp, mut to_rmcp) = tokio::io::split(shim_side);
    let stdout = std::sync::Arc::new(tokio::sync::Mutex::new(tokio::io::stdout()));
    let writer = stdout.clone();
    let relay = tokio::spawn(async move {
        let mut lines = BufReader::new(from_rmcp);
        let mut line = Vec::new();
        while lines.read_until(b'\n', &mut line).await.unwrap_or(0) > 0 {
            let mut out = writer.lock().await;
            if out.write_all(&line).await.and(out.flush().await).is_err() {
                break;
            }
            line.clear();
        }
    });
    let mut input = BufReader::new(tokio::io::stdin());
    let mut line = Vec::new();
    while let Ok(Some(())) = read_line(&mut input, &mut line).await {
        match engine_facade_mcp::route(&line) {
            Route::Silent => {}
            Route::Reply(text) => {
                let mut out = stdout.lock().await;
                if out
                    .write_all(format!("{text}\n").as_bytes())
                    .await
                    .and(out.flush().await)
                    .is_err()
                {
                    break;
                }
            }
            Route::Serve { canonical, .. } => {
                if to_rmcp
                    .write_all(format!("{canonical}\n").as_bytes())
                    .await
                    .is_err()
                {
                    break;
                }
            }
        }
    }
    let _ = to_rmcp.shutdown().await;
    drop(to_rmcp);
    let _ = service.waiting().await;
    let _ = relay.await;
    ExitCode::SUCCESS
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args == ["--help"] || args == ["stdio", "--help"] {
        println!("{USAGE}\n{RETRY_GUIDANCE}");
        return ExitCode::SUCCESS;
    }
    match args.first().map(String::as_str) {
        Some("generate") => match generate(&args[1..]) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("engine-facade-cli: generation refused");
                eprintln!("{}", e.to_json());
                ExitCode::FAILURE
            }
        },
        Some("stdio") => {
            let server = match serve_setup(&args[1..]) {
                Ok(server) => server,
                Err(e) => {
                    eprintln!("engine-facade-cli: {e}");
                    return ExitCode::FAILURE;
                }
            };
            let runtime = match tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
            {
                Ok(runtime) => runtime,
                Err(e) => {
                    eprintln!("engine-facade-cli: {e}");
                    return ExitCode::FAILURE;
                }
            };
            runtime.block_on(serve(server))
        }
        _ => {
            eprintln!("{USAGE}\n{RETRY_GUIDANCE}");
            ExitCode::from(2)
        }
    }
}
