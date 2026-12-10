use engine_core::Workbook;

static mut OUT: [u8; 256] = [0; 256];

#[no_mangle]
pub extern "C" fn alloc(len: usize) -> *mut u8 {
    let mut v = Vec::<u8>::with_capacity(len);
    let p = v.as_mut_ptr();
    std::mem::forget(v);
    p
}

/// Creates a workbook, writes `input` (UTF-8, `len` bytes) to A1 and a few
/// fixed cells, evaluates, and returns the byte length of A1's value written
/// to the static output buffer (or -1 on error).
#[no_mangle]
pub extern "C" fn eval_a1(ptr: *const u8, len: usize) -> i32 {
    let input = unsafe { std::str::from_utf8_unchecked(std::slice::from_raw_parts(ptr, len)) };
    let Ok(mut wb) = Workbook::new() else { return -1 };
    let _ = wb.set_user_input(0, 2, 1, "2");
    let _ = wb.set_user_input(0, 3, 1, "3");
    if wb.set_user_input(0, 1, 1, input).is_err() {
        return -1;
    }
    let _ = wb.evaluate();
    let s = match wb.cell_value(0, 1, 1) {
        Ok(v) => format!("{v:?}"),
        Err(e) => e,
    };
    let b = s.as_bytes();
    let n = b.len().min(256);
    unsafe { std::ptr::copy_nonoverlapping(b.as_ptr(), &raw mut OUT as *mut u8, n) };
    n as i32
}

#[no_mangle]
pub extern "C" fn out_ptr() -> *const u8 {
    &raw const OUT as *const u8
}
