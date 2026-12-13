//! Process guards: allocation failure reporting and the per-case watchdog.

use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const EXIT_FAILURES: i32 = 1;
pub const EXIT_HANG: i32 = 3;
pub const EXIT_ALLOC: i32 = 4;

/// A JSON prefix such as {"phase":"sweep","case":7,"fn":"FACT","formula":"=FACT(1E308)"
/// without the closing brace, kept ready so the fatal paths need no allocation.
static CONTEXT: Mutex<String> = Mutex::new(String::new());
static BUSY_SINCE_MS: AtomicU64 = AtomicU64::new(0);
static IN_FATAL: AtomicBool = AtomicBool::new(false);
static START: OnceLock<Instant> = OnceLock::new();

fn now_ms() -> u64 {
    START.get_or_init(Instant::now).elapsed().as_millis() as u64 + 1
}

fn raw_write(bytes: &[u8]) {
    let mut rest = bytes;
    while !rest.is_empty() {
        let n = unsafe { libc::write(1, rest.as_ptr().cast(), rest.len()) };
        if n <= 0 {
            return;
        }
        rest = &rest[n as usize..];
    }
}

/// Print one M9-FATAL line for the current case and leave the process at once.
/// The engine call cannot be interrupted, so the case ends the process.
pub fn fatal(kind: &str, detail: &str) -> ! {
    if IN_FATAL.swap(true, Ordering::SeqCst) {
        unsafe { libc::_exit(EXIT_ALLOC) }
    }
    use std::io::Write;
    let _ = std::io::stdout().flush();
    raw_write(b"M9-FATAL ");
    match CONTEXT.try_lock() {
        Ok(context) if !context.is_empty() => raw_write(context.as_bytes()),
        _ => raw_write(b"{\"case\":null"),
    }
    raw_write(b",\"kind\":\"");
    raw_write(kind.as_bytes());
    raw_write(b"\",\"detail\":\"");
    raw_write(detail.as_bytes());
    raw_write(b"\"}\n");
    let code = if kind == "hang" {
        EXIT_HANG
    } else {
        EXIT_ALLOC
    };
    unsafe { libc::_exit(code) }
}

fn alloc_failed(size: usize) -> ! {
    let mut digits = [0u8; 20];
    let mut i = digits.len();
    let mut n = size;
    loop {
        i -= 1;
        digits[i] = b'0' + (n % 10) as u8;
        n /= 10;
        if n == 0 {
            break;
        }
    }
    let mut detail = [0u8; 64];
    let prefix = b"failed request of ";
    detail[..prefix.len()].copy_from_slice(prefix);
    let tail = &digits[i..];
    detail[prefix.len()..prefix.len() + tail.len()].copy_from_slice(tail);
    let end = prefix.len() + tail.len();
    let suffix = b" bytes";
    detail[end..end + suffix.len()].copy_from_slice(suffix);
    let text = std::str::from_utf8(&detail[..end + suffix.len()]).unwrap_or("failed request");
    fatal("alloc-abort", text)
}

/// The system allocator, except that a refused request (RLIMIT_AS) is reported
/// as an allocation abort of the current case instead of a bare abort.
pub struct Guard;

unsafe impl GlobalAlloc for Guard {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc(layout);
        if p.is_null() {
            alloc_failed(layout.size());
        }
        p
    }
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        let p = System.alloc_zeroed(layout);
        if p.is_null() {
            alloc_failed(layout.size());
        }
        p
    }
    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        let p = System.realloc(ptr, layout, size);
        if p.is_null() {
            alloc_failed(size);
        }
        p
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        System.dealloc(ptr, layout)
    }
}

/// Cap the address space so that a gigabyte-scale request fails instead of
/// swapping the machine (wasm32 has 4 GiB of linear memory at most).
pub fn limit_address_space(bytes: u64) {
    let limit = libc::rlimit {
        rlim_cur: bytes,
        rlim_max: bytes,
    };
    let mut current = libc::rlimit {
        rlim_cur: 0,
        rlim_max: 0,
    };
    unsafe {
        libc::getrlimit(libc::RLIMIT_AS, &mut current);
        if current.rlim_cur == libc::RLIM_INFINITY || current.rlim_cur > bytes {
            assert_eq!(libc::setrlimit(libc::RLIMIT_AS, &limit), 0, "setrlimit");
        }
    }
}

/// Start the watchdog thread once. A case running longer than bound ends the process.
pub fn start_watchdog(bound: Duration) {
    now_ms();
    let bound_ms = bound.as_millis() as u64;
    let tick = Duration::from_millis((bound_ms / 20).clamp(1, 50));
    std::thread::Builder::new()
        .name("m9-watchdog".into())
        .spawn(move || loop {
            std::thread::sleep(tick);
            let since = BUSY_SINCE_MS.load(Ordering::SeqCst);
            if since != 0 && now_ms().saturating_sub(since) > bound_ms {
                fatal("hang", "case exceeded the time bound");
            }
        })
        .unwrap();
}

static PROGRESS_FD: std::sync::atomic::AtomicI32 = std::sync::atomic::AtomicI32::new(-1);

/// Record each case's context in this file before it runs, so a driver can
/// attribute a death the process could not report itself (a signal).
pub fn progress_file(path: &str) {
    let file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(path)
        .unwrap_or_else(|e| panic!("progress file {path}: {e}"));
    use std::os::fd::IntoRawFd;
    PROGRESS_FD.store(file.into_raw_fd(), Ordering::SeqCst);
}

pub fn arm(context: String) {
    let fd = PROGRESS_FD.load(Ordering::SeqCst);
    if fd >= 0 {
        unsafe {
            libc::ftruncate(fd, 0);
            libc::pwrite(fd, context.as_ptr().cast(), context.len(), 0);
            libc::pwrite(fd, b"}".as_ptr().cast(), 1, context.len() as libc::off_t);
        }
    }
    *CONTEXT.lock().unwrap_or_else(|e| e.into_inner()) = context;
    BUSY_SINCE_MS.store(now_ms(), Ordering::SeqCst);
}

pub fn disarm() {
    BUSY_SINCE_MS.store(0, Ordering::SeqCst);
}
