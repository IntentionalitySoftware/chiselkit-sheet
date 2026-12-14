//! A host-agnostic C ABI over engine-core: no wasm-bindgen, no imports.
//!
//! The host copies a UTF-8 JSON request into the buffer `ck_alloc(len)`
//! returns, calls `ck_run(ptr, len)`, and reads that many bytes of JSON at
//! `ck_out_ptr()`. Each request starts a fresh workbook:
//!
//! * request `{"batches":[{"ops":[...],"clock_ms":n,"seed":n},...]}`, the M2
//!   transaction of each batch, applied in order;
//! * response `{"sheets":[[id,name],...],"diffs":[{"Ok":MutationDiff}|
//!   {"Err":message},...],"cells":[{"sheet_id","row","col","value"},...]}`,
//!   cells sorted by stable sheet ID, row and column: every authored cell and
//!   every cell with a nonblank value, numbers as their binary64 bits.
//!
//! The XLSX build also exports `ck_xlsx_roundtrip(ptr, len)`: the input is an
//! .xlsx file, the output the exported .xlsx after recalculation.

mod json;
#[cfg(feature = "sessions")]
mod session;
#[cfg(feature = "sessions")]
pub use session::{Sessions, SESSION_ABI};

use engine_core::{CellValue, Workbook};

fn error(message: impl std::fmt::Display) -> String {
    let mut out = String::from("{\"error\":");
    json::string(&mut out, &message.to_string());
    out.push('}');
    out
}

/// Runs one JSON request; see the crate documentation.
pub fn run_json(request: &str) -> String {
    let batches = match json::parse(request).and_then(|r| json::batches(&r)) {
        Ok(b) => b,
        Err(e) => return error(e),
    };
    let mut book = match Workbook::new() {
        Ok(book) => book,
        Err(e) => return error(e),
    };
    let diffs: Vec<_> = batches
        .into_iter()
        .map(|b| book.apply_batch(b.ops, b.clock_ms, b.seed).map(|(d, _)| d))
        .collect();
    let sheets = book.sheet_catalog();
    let mut addresses = book.cell_addresses();
    addresses.sort_unstable();
    let mut out = String::from("{\"sheets\":[");
    for (i, (id, name)) in sheets.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push_str(&format!("[{id},"));
        json::string(&mut out, name);
        out.push(']');
    }
    out.push_str("],\"diffs\":[");
    for (i, d) in diffs.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        json::outcome(&mut out, d);
    }
    out.push_str("],\"cells\":[");
    let mut first = true;
    for (sheet_id, row, col) in addresses {
        let Some(index) = sheets.iter().position(|(id, _)| *id == sheet_id) else {
            continue;
        };
        let value = match book.cell_value(index as u32, row, col) {
            Ok(value) => value,
            Err(e) => return error(e),
        };
        let authored = matches!(book.cell_input(sheet_id, row, col), Ok(Some(_)));
        if value == CellValue::Blank && !authored {
            continue;
        }
        if !first {
            out.push(',');
        }
        first = false;
        out.push_str(&format!("{{\"sheet_id\":{sheet_id},\"row\":{row},\"col\":{col},\"value\":"));
        json::value(&mut out, &value);
        out.push('}');
    }
    out.push_str("]}");
    out
}

/// Imports an .xlsx file, recalculates it and exports it again.
#[cfg(feature = "xlsx_io")]
pub fn xlsx_roundtrip(bytes: &[u8]) -> Result<Vec<u8>, String> {
    use ironcalc::export::save_xlsx_to_writer_with_calc;
    use ironcalc::import::{load_calc_properties_from_xlsx_bytes, load_from_xlsx_bytes};
    let workbook = load_from_xlsx_bytes(bytes, "workbook", "en", "UTC").map_err(|e| e.to_string())?;
    let calc = load_calc_properties_from_xlsx_bytes(bytes).map_err(|e| e.to_string())?;
    let mut model = engine_core::import_model(workbook)?;
    engine_core::recalculate_model(&mut model, 0, 0);
    let cursor = save_xlsx_to_writer_with_calc(&model, &calc, std::io::Cursor::new(Vec::new()))
        .map_err(|e| e.to_string())?;
    Ok(cursor.into_inner())
}

#[cfg(target_arch = "wasm32")]
mod abi {
    use std::cell::RefCell;

    thread_local! {
        static INPUT: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
        static OUTPUT: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
        #[cfg(feature = "sessions")]
        static SESSIONS: RefCell<super::Sessions> = RefCell::new(super::Sessions::default());
    }

    fn respond(out: Vec<u8>) -> usize {
        let n = out.len();
        OUTPUT.with(|o| *o.borrow_mut() = out);
        n
    }

    fn input(ptr: *const u8, len: usize) -> Vec<u8> {
        INPUT.with(|i| {
            let buffer = i.borrow();
            if buffer.as_ptr() == ptr && len <= buffer.len() {
                buffer[..len].to_vec()
            } else {
                Vec::new()
            }
        })
    }

    /// A buffer of `len` bytes for the next request.
    #[no_mangle]
    pub extern "C" fn ck_alloc(len: usize) -> *mut u8 {
        INPUT.with(|i| {
            let mut buffer = i.borrow_mut();
            *buffer = vec![0; len];
            buffer.as_mut_ptr()
        })
    }

    /// Runs the JSON request in the `ck_alloc` buffer; returns the byte
    /// length of the response at `ck_out_ptr()`.
    #[no_mangle]
    pub extern "C" fn ck_run(ptr: *const u8, len: usize) -> usize {
        let request = input(ptr, len);
        let response = match std::str::from_utf8(&request) {
            Ok(text) => super::run_json(text),
            Err(e) => super::error(e),
        };
        respond(response.into_bytes())
    }

    /// The last response.
    #[no_mangle]
    pub extern "C" fn ck_out_ptr() -> *const u8 {
        OUTPUT.with(|o| o.borrow().as_ptr())
    }

    #[cfg(feature = "sessions")]
    #[no_mangle]
    pub extern "C" fn ck_session_version() -> u32 {
        super::SESSION_ABI
    }

    #[cfg(feature = "sessions")]
    #[no_mangle]
    pub extern "C" fn ck_session(ptr: *const u8, json_len: usize, file_len: usize) -> usize {
        INPUT.with(|i| {
            let buffer = i.borrow();
            if ptr != buffer.as_ptr() || json_len.checked_add(file_len) != Some(buffer.len()) {
                return respond(super::error("InvalidRequest").into_bytes());
            }
            let (request, file) = buffer.split_at(json_len);
            respond(SESSIONS.with(|sessions| sessions.borrow_mut().call(request, file)))
        })
    }

    /// Imports, recalculates and exports the .xlsx file in the `ck_alloc`
    /// buffer; returns the byte length of the exported file at
    /// `ck_out_ptr()`, or 0 on failure.
    #[cfg(feature = "xlsx_io")]
    #[no_mangle]
    pub extern "C" fn ck_xlsx_roundtrip(ptr: *const u8, len: usize) -> usize {
        let file = input(ptr, len);
        respond(super::xlsx_roundtrip(&file).unwrap_or_default())
    }
}
