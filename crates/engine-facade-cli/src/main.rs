//! `engine-facade-cli generate` writes a bundle or refuses with a typed JSON
//! error; `engine-facade-cli stdio` serves one bundle as an MCP server over
//! NDJSON stdio. The server knows only the generated handler: `tools/list` and
//! `tools/call`, dispatched by [`Facade::call`].

use std::borrow::Cow;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use engine_core::RowDelta;
use engine_facade::{Facade, FacadeError, Outcome};
use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ErrorData, Implementation,
    ListToolsResult, PaginatedRequestParams, ProtocolVersion, ServerCapabilities, ServerConfig,
    Tool,
};
use rmcp::service::RequestContext;
use rmcp::{RoleServer, ServerHandler, ServiceExt};
use serde::Deserialize;
use serde_json::Value;

const USAGE: &str = "usage: engine-facade-cli generate --book <book.json> --facade <app.facade.json> --out <bundle.json> --budget <tokens>\n       engine-facade-cli stdio --bundle <bundle.json> [--host <host.json>] [--journal <journal.jsonl>]";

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
    journal: Option<std::fs::File>,
}

struct Server {
    tools: Vec<Tool>,
    edit: Option<HostInputs>,
    state: Mutex<State>,
}

impl Server {
    fn dispatch(&self, name: &str, arguments: Value) -> Result<CallToolResult, ErrorData> {
        let mut state = self.state.lock().unwrap_or_else(|e| e.into_inner());
        let before = state.facade.tx();
        let host = live(self.edit);
        let outcome = state
            .facade
            .call(name, &arguments, host.clock_ms, host.seed);
        let result = match outcome {
            Outcome::UnknownTool => {
                return Err(ErrorData::invalid_params(
                    format!("Unknown tool: {name}"),
                    None,
                ))
            }
            Outcome::Result(result) => result,
        };
        let State { facade, journal } = &mut *state;
        if let Some(file) = journal {
            append(file, &facade.journal()[before as usize..]).map_err(|e| {
                ErrorData::internal_error(format!("journal write failed: {e}"), None)
            })?;
        }
        serde_json::from_value(result).map_err(|e| ErrorData::internal_error(e.to_string(), None))
    }
}

fn append(file: &mut std::fs::File, deltas: &[RowDelta]) -> std::io::Result<()> {
    if deltas.is_empty() {
        return Ok(());
    }
    let mut text = String::new();
    for delta in deltas {
        text.push_str(&serde_json::to_string(delta)?);
        text.push('\n');
    }
    file.write_all(text.as_bytes())?;
    file.sync_data()
}

impl ServerHandler for Server {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_protocol_version(ProtocolVersion::V_2025_06_18)
            .with_server_info(Implementation::new(
                "engine-facade-cli",
                env!("CARGO_PKG_VERSION"),
            ))
    }

    fn supported_protocol_versions(&self) -> Cow<'static, [ProtocolVersion]> {
        Cow::Owned(vec![ProtocolVersion::V_2025_06_18])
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
        _context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let arguments = request.arguments.map(Value::Object).unwrap_or(Value::Null);
        self.dispatch(&request.name, arguments)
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
    let recorded: Vec<RowDelta> = match journal {
        Some(path) if Path::new(path).exists() => read(Path::new(path))?
            .lines()
            .filter(|l| !l.trim().is_empty())
            .map(serde_json::from_str)
            .collect::<Result<_, _>>()
            .map_err(|e| format!("{path}: {e}"))?,
        _ => Vec::new(),
    };
    let facade = if recorded.is_empty() {
        let load = live(host.load);
        Facade::load(&bundle, load.clock_ms, load.seed)
    } else {
        Facade::restore(&bundle, &recorded)
    }
    .map_err(|e| e.to_json())?;
    let mut file = match journal {
        Some(path) => Some(
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(path)
                .map_err(|e| format!("{path}: {e}"))?,
        ),
        None => None,
    };
    if let Some(file) = &mut file {
        append(file, &facade.journal()[recorded.len()..]).map_err(|e| e.to_string())?;
    }
    let tools = serde_json::from_value(facade.tools().clone()).map_err(|e| e.to_string())?;
    Ok(Server {
        tools,
        edit: host.edit,
        state: Mutex::new(State {
            facade,
            journal: file,
        }),
    })
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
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
            runtime.block_on(async {
                match server.serve(rmcp::transport::stdio()).await {
                    Ok(service) => {
                        let _ = service.waiting().await;
                        ExitCode::SUCCESS
                    }
                    Err(e) => {
                        eprintln!("engine-facade-cli: initialize failed: {e}");
                        ExitCode::FAILURE
                    }
                }
            })
        }
        _ => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}
