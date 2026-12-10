use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ErrorData,
    Implementation, ListToolsResult, PaginatedRequestParams, ServerCapabilities, ServerConfig,
    Tool,
};
use rmcp::service::RequestContext;
use rmcp::{RoleServer, ServerHandler, ServiceExt};
use serde_json::Value;

use engine_facade::FacadeRuntime;

const HOST_SEED: u64 = 0x5EED_0000;

struct Args {
    book: PathBuf,
    facade: PathBuf,
    journal: Option<PathBuf>,
}

fn parse_args() -> Result<Args, String> {
    let mut book = None;
    let mut facade = None;
    let mut journal = None;
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        let mut val = |flag: &str| {
            it.next()
                .map(PathBuf::from)
                .ok_or(format!("{flag} needs a value"))
        };
        match a.as_str() {
            "--book" => book = Some(val("--book")?),
            "--facade" => facade = Some(val("--facade")?),
            "--journal" => journal = Some(val("--journal")?),
            _ => return Err(format!("unknown argument {a}")),
        }
    }
    Ok(Args {
        book: book.ok_or("--book is required")?,
        facade: facade.ok_or("--facade is required")?,
        journal,
    })
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

struct State {
    runtime: FacadeRuntime,
    seed: u64,
    journal: Option<File>,
    journaled: usize,
}

impl State {
    fn flush_journal(&mut self) -> Result<(), String> {
        let Some(file) = self.journal.as_mut() else {
            return Ok(());
        };
        let all: Vec<Value> =
            serde_json::from_str(&self.runtime.journal_json()).map_err(|e| e.to_string())?;
        if all.len() <= self.journaled {
            return Ok(());
        }
        let mut buf = String::new();
        for d in &all[self.journaled..] {
            buf.push_str(&d.to_string());
            buf.push('\n');
        }
        file.write_all(buf.as_bytes())
            .and_then(|_| file.sync_data())
            .map_err(|e| e.to_string())?;
        self.journaled = all.len();
        Ok(())
    }
}

struct FacadeServer {
    tools: Vec<Tool>,
    state: Mutex<State>,
}

impl FacadeServer {
    fn dispatch(&self, name: &str, args: Value) -> Result<CallToolResult, ErrorData> {
        let mut st = self.state.lock().unwrap();
        st.seed = st.seed.wrapping_add(1);
        let seed = st.seed;
        let out = st.runtime.call(name, &args, now_ms(), seed);
        if out["ok"].as_bool() == Some(true) {
            st.flush_journal().map_err(|e| {
                ErrorData::internal_error(format!("journal write failed: {e}"), None)
            })?;
            let text = out["text"].as_str().unwrap_or_default().to_string();
            let mut r = CallToolResult::success(vec![ContentBlock::text(text)]);
            r.structured_content = out.get("structured").cloned();
            return Ok(r);
        }
        let code = out["error"]["code"].as_str().unwrap_or("engine");
        let message = out["error"]["message"].as_str().unwrap_or("unknown error");
        if code == "unknown_tool" {
            return Err(ErrorData::invalid_params(
                format!("Unknown tool: {name}"),
                None,
            ));
        }
        Ok(CallToolResult::error(vec![ContentBlock::text(format!(
            "{code}: {message}"
        ))]))
    }
}

impl ServerHandler for FacadeServer {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("facade-mcp-native", env!("CARGO_PKG_VERSION")),
        )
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
        let args = Value::Object(request.arguments.unwrap_or_default());
        self.dispatch(&request.name, args)
            .map(CallToolResponse::from)
    }
}

fn read(p: &PathBuf) -> Result<String, String> {
    std::fs::read_to_string(p).map_err(|e| format!("{}: {e}", p.display()))
}

fn build(args: &Args) -> Result<FacadeServer, String> {
    let book = read(&args.book)?;
    let facade = read(&args.facade)?;
    let mut restored = 0usize;
    let runtime = match &args.journal {
        Some(p) if p.exists() => {
            let deltas = read(p)?
                .lines()
                .filter(|l| !l.trim().is_empty())
                .map(serde_json::from_str::<Value>)
                .collect::<Result<Vec<_>, _>>()
                .map_err(|e| format!("{}: bad journal line: {e}", p.display()))?;
            restored = deltas.len();
            FacadeRuntime::restore(&book, &facade, &Value::Array(deltas).to_string())?
        }
        _ => FacadeRuntime::load(&book, &facade, now_ms(), HOST_SEED)?,
    };
    let tools = runtime
        .tools()
        .into_iter()
        .map(serde_json::from_value::<Tool>)
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("facade tool is not a valid MCP Tool: {e}"))?;
    let journaled = serde_json::from_str::<Vec<Value>>(&runtime.journal_json())
        .map(|v| v.len())
        .unwrap_or(0);
    let journal = match &args.journal {
        Some(p) => Some(
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(p)
                .map_err(|e| format!("{}: {e}", p.display()))?,
        ),
        None => None,
    };
    eprintln!(
        "facade-mcp-native: {} tools, {restored} journal deltas restored",
        tools.len()
    );
    Ok(FacadeServer {
        tools,
        state: Mutex::new(State {
            runtime,
            seed: HOST_SEED,
            journal,
            journaled,
        }),
    })
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let server = match parse_args().and_then(|a| build(&a)) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("facade-mcp-native: {e}");
            eprintln!("usage: facade-mcp-native --book <book.json> --facade <app.facade.json> [--journal <path>]");
            std::process::exit(2);
        }
    };
    let service = match server.serve(rmcp::transport::stdio()).await {
        Ok(s) => s,
        Err(e) => {
            eprintln!("facade-mcp-native: initialize failed: {e}");
            std::process::exit(1);
        }
    };
    let _ = service.waiting().await;
}
