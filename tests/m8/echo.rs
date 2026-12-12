//! Transport control only. Echo the host's request instead of running an engine.
use std::cell::RefCell;

thread_local! {
    static INPUT: RefCell<Vec<u8>> = RefCell::default();
    static OUT: RefCell<Vec<u8>> = RefCell::default();
}

#[no_mangle]
pub extern "C" fn ck_session_version() -> u32 {
    1
}

#[no_mangle]
pub extern "C" fn ck_alloc(n: usize) -> *mut u8 {
    INPUT.with(|v| {
        v.borrow_mut().resize(n, 0);
        v.borrow_mut().as_mut_ptr()
    })
}

#[no_mangle]
pub extern "C" fn ck_session(p: *const u8, n: usize, m: usize) -> usize {
    INPUT.with(|v| {
        OUT.with(|w| {
            let input = v.borrow();
            let mut out = w.borrow_mut();
            out.clear();
            if p != input.as_ptr() || n.checked_add(m) != Some(input.len()) {
                out.extend_from_slice(br#"{"error":"InvalidRequest"}"#);
            } else {
                out.extend_from_slice(br#"{"ok":"#);
                out.extend_from_slice(&input[..n]);
                out.push(b'}');
            }
            out.len()
        })
    })
}

#[no_mangle]
pub extern "C" fn ck_out_ptr() -> *const u8 {
    OUT.with(|v| v.borrow().as_ptr())
}
