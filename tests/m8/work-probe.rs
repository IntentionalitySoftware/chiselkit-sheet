use std::alloc::{GlobalAlloc, Layout, System};
use std::hint::black_box;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

const ROWS: usize = 1 << 20;
const LOOKUPS: u64 = 300;
static BYTES: AtomicU64 = AtomicU64::new(0);
static LARGE: AtomicU64 = AtomicU64::new(0);

#[global_allocator]
static ALLOCATOR: Probe = Probe;
struct Probe;

fn record(size: usize) {
    BYTES.fetch_add(size as u64, Relaxed);
    if size >= ROWS {
        LARGE.fetch_add(1, Relaxed);
    }
}

unsafe impl GlobalAlloc for Probe {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        record(layout.size());
        unsafe { System.alloc(layout) }
    }

    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        record(layout.size());
        unsafe { System.alloc_zeroed(layout) }
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        record(size);
        unsafe { System.realloc(ptr, layout, size) }
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        unsafe { System.dealloc(ptr, layout) }
    }
}

#[derive(Debug)]
struct Work {
    bytes: u64,
    requests_at_least_1_mib: u64,
}

impl Work {
    fn bounded(&self) -> bool {
        self.bytes <= 64 << 20 && self.requests_at_least_1_mib <= 4
    }
}

fn measure(run: impl FnOnce()) -> Work {
    let bytes = BYTES.load(Relaxed);
    let large = LARGE.load(Relaxed);
    run();
    Work {
        bytes: BYTES.load(Relaxed) - bytes,
        requests_at_least_1_mib: LARGE.load(Relaxed) - large,
    }
}

pub fn control() {
    let control = measure(|| {
        for _ in 0..LOOKUPS {
            black_box(Vec::<u8>::with_capacity(ROWS));
        }
    });
    assert!(control.requests_at_least_1_mib >= LOOKUPS);
    assert!(control.bytes >= LOOKUPS * ROWS as u64 && !control.bounded());
    assert!(measure(|| drop(black_box(Vec::<u8>::with_capacity(300)))).bounded());
}

#[test]
fn repeated_materialization_is_rejected() {
    control();
}

pub fn check(fixtures: &Path, run: impl Fn(&[u8])) {
    control();
    for file in ["lookup-bounded.xlsx", "lookup-whole.xlsx"] {
        let xlsx = std::fs::read(fixtures.join(file)).unwrap();
        let work = measure(|| run(&xlsx));
        println!("{file}: {work:?}");
        assert!(
            work.bounded(),
            "{file}: repeated column allocation or excessive total work"
        );
    }
}
