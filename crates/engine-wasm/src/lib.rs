//! Host-agnostic C ABI over engine-core: no wasm-bindgen, no imports.
//! The host writes a UTF-8 JSON request into memory from `ck_alloc`, calls
//! `ck_run`, and reads the JSON response at `ck_out_ptr()`/`ck_out_len()`.

use engine_core::{CellValue, Edit, Workbook};
use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
struct Batch {
    ops: Vec<Edit>,
    clock_ms: i64,
    seed: u64,
}

#[derive(Deserialize)]
struct Request {
    batches: Vec<Batch>,
    #[serde(default)]
    max_stack: Option<u64>,
    #[serde(default)]
    max_depth: Option<u64>,
}

#[derive(Serialize)]
struct Cell {
    sheet_id: u32,
    row: i32,
    col: i32,
    value: CellValue,
}

#[derive(Serialize)]
struct Response {
    sheets: Vec<(u32, String)>,
    diffs: Vec<Result<engine_core::MutationDiff, String>>,
    cells: Vec<Cell>,
}

pub fn run_json(request: &str) -> String {
    let request: Request = match serde_json::from_str(request) {
        Ok(r) => r,
        Err(e) => return format!("{{\"error\":{}}}", serde_json::Value::String(e.to_string())),
    };
    let mut wb = match Workbook::new() {
        Ok(wb) => wb,
        Err(e) => return format!("{{\"error\":{}}}", serde_json::Value::String(e)),
    };
    if let Some(bytes) = request.max_stack {
        wb.set_max_evaluation_stack(bytes.min(usize::MAX as u64) as usize);
    }
    if let Some(depth) = request.max_depth {
        wb.set_max_evaluation_depth(depth as usize);
    }
    let diffs = request
        .batches
        .into_iter()
        .map(|b| wb.apply_batch(b.ops, b.clock_ms, b.seed).map(|(d, _)| d))
        .collect();
    let sheets = wb.sheet_catalog();
    let mut addresses = wb.cell_addresses();
    addresses.sort();
    let cells = addresses
        .into_iter()
        .map(|(sheet_id, row, col)| {
            let index = sheets.iter().position(|(id, _)| *id == sheet_id).unwrap_or(0) as u32;
            let value = wb
                .cell_value(index, row, col)
                .unwrap_or_else(|e| CellValue::Error(format!("read: {e}")));
            Cell { sheet_id, row, col, value }
        })
        .collect();
    serde_json::to_string(&Response { sheets, diffs, cells }).unwrap_or_default()
}

static mut OUT: Vec<u8> = Vec::new();

#[no_mangle]
pub extern "C" fn ck_alloc(len: usize) -> *mut u8 {
    let mut buf = Vec::<u8>::with_capacity(len);
    let ptr = buf.as_mut_ptr();
    std::mem::forget(buf);
    ptr
}

/// # Safety
/// `ptr`/`len` must come from `ck_alloc` and hold UTF-8 JSON.
#[no_mangle]
pub unsafe extern "C" fn ck_run(ptr: *mut u8, len: usize) -> usize {
    let input = Vec::from_raw_parts(ptr, len, len);
    let out = run_json(std::str::from_utf8(&input).unwrap_or("")).into_bytes();
    let n = out.len();
    #[allow(static_mut_refs)]
    {
        OUT = out;
    }
    n
}

#[no_mangle]
pub extern "C" fn ck_out_ptr() -> *const u8 {
    #[allow(static_mut_refs)]
    unsafe {
        OUT.as_ptr()
    }
}
