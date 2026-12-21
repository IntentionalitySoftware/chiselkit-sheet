//! The value digest that a cold open must reproduce. Version 1 (M8) hashes one
//! line per populated cell; version 2 (DAV-25 decision B) hashes the same
//! lines per block of 64 rows and then the list of block hashes, so a write
//! rehashes only the blocks it changed.

use std::collections::{BTreeMap, BTreeSet};

use engine_core::{CellValue, Workbook};
use sha2::{Digest, Sha256};

use super::hex;

/// The rows of one block: rows 1 to 64 are block 0.
pub(super) const BLOCK_ROWS: i32 = 64;
const V2_HEADER: &[u8] = b"chiselkit-sheet value digest 2\n";

/// `(stable sheet ID, block)` of every block that holds a populated cell,
/// with the SHA-256 of its lines.
pub(super) type Blocks = BTreeMap<(u32, u32), [u8; 32]>;

pub(super) fn block_of(row: i32) -> u32 {
    ((row - 1) / BLOCK_ROWS) as u32
}

/// A populated cell's compact `[sheet_id,row,col,raw_or_null,typed_value]`
/// line, ended by a newline; `None` for a cell that is neither authored nor
/// nonblank (`Workbook::populated_cells`).
fn line(book: &Workbook, index: u32, (s, r, c): (u32, i32, i32)) -> Option<String> {
    let value = book.cell_value(index, r, c);
    let raw = book.cell_input(s, r, c).ok().flatten().filter(|v| !v.is_empty());
    if raw.is_none() && matches!(value, Ok(CellValue::Blank)) {
        return None;
    }
    let mut line = serde_json::to_string(&(s, r, c, raw, value.unwrap_or(CellValue::Blank))).unwrap_or_default();
    line.push('\n');
    Some(line)
}

/// Every authored or occupied cell of the workbook, sorted by address.
fn addresses(book: &Workbook) -> Vec<(u32, i32, i32)> {
    let mut cells = book.cell_addresses();
    cells.sort_unstable();
    cells.dedup();
    cells
}

fn index_of(catalog: &[(u32, String)], sheet_id: u32) -> u32 {
    catalog.iter().position(|x| x.0 == sheet_id).unwrap_or_default() as u32
}

/// Version 1: the SHA-256 of every populated cell's line, sorted by address.
pub(super) fn v1(book: &Workbook) -> String {
    let catalog = book.sheet_catalog();
    let mut hash = Sha256::new();
    for key in addresses(book) {
        if let Some(line) = line(book, index_of(&catalog, key.0), key) {
            hash.update(line.as_bytes());
        }
    }
    format!("{:x}", hash.finalize())
}

/// Every block of the workbook hashed from scratch, and how many cells that hashed.
pub(super) fn blocks(book: &Workbook) -> (Blocks, usize) {
    let catalog = book.sheet_catalog();
    let mut blocks = Blocks::new();
    let mut hashed = 0;
    let mut open: Option<((u32, u32), Sha256)> = None;
    for key in addresses(book) {
        let Some(line) = line(book, index_of(&catalog, key.0), key) else {
            continue;
        };
        let at = (key.0, block_of(key.1));
        if open.as_ref().is_some_and(|(k, _)| *k != at) {
            if let Some((k, hash)) = open.take() {
                blocks.insert(k, hash.finalize().into());
            }
        }
        open.get_or_insert_with(|| (at, Sha256::new())).1.update(line.as_bytes());
        hashed += 1;
    }
    if let Some((k, hash)) = open {
        blocks.insert(k, hash.finalize().into());
    }
    (blocks, hashed)
}

/// Rehashes the `dirty` blocks in place, dropping those left empty, and
/// answers how many cells that hashed.
pub(super) fn rehash(book: &Workbook, blocks: &mut Blocks, dirty: BTreeSet<(u32, u32)>) -> usize {
    let catalog = book.sheet_catalog();
    let mut hashed = 0;
    for (s, block) in dirty {
        let first = block as i32 * BLOCK_ROWS + 1;
        let index = index_of(&catalog, s);
        let mut hash = Sha256::new();
        let mut any = false;
        for (r, c) in book.cell_addresses_in_rows(s, first, first + BLOCK_ROWS - 1) {
            if let Some(line) = line(book, index, (s, r, c)) {
                hash.update(line.as_bytes());
                hashed += 1;
                any = true;
            }
        }
        if any {
            blocks.insert((s, block), hash.finalize().into());
        } else {
            blocks.remove(&(s, block));
        }
    }
    hashed
}

/// Version 2: the SHA-256 of a header line and one `sheet_id block hash`
/// line per nonempty block, in order of sheet ID and block.
pub(super) fn v2(blocks: &Blocks) -> String {
    let mut hash = Sha256::new();
    hash.update(V2_HEADER);
    for (&(s, block), digest) in blocks {
        hash.update(format!("{s} {block} {}\n", hex(digest)).as_bytes());
    }
    format!("{:x}", hash.finalize())
}

#[cfg(test)]
mod tests {
    use super::super::Sessions;
    use serde_json::{json, Value};

    fn call(s: &mut Sessions, request: Value, file: &[u8]) -> Value {
        serde_json::from_slice(&s.call(request.to_string().as_bytes(), file)).unwrap()
    }

    fn digest(s: &mut Sessions, h: &str, version: Value) -> Value {
        call(s, json!({"op": "digest", "handle": h, "version": version}), &[])
    }

    fn writes() -> Vec<(Value, &'static [u8])> {
        let apply = |entries: Value| json!({"op": "apply2", "unbounded": false, "entries": entries});
        vec![
            (apply(json!([{"ref": "A1", "input": "5"}, {"ref": "B64", "input": "=A1*2"}, {"ref": "C65", "input": "=B64+1"}])), b""),
            (apply(json!([{"ref": "D200", "input": "x"}, {"ref": "E1", "input": "=SEQUENCE(A1*20)"}])), b""),
            (apply(json!([{"ref": "A1", "input": "2"}])), b""),
            (apply(json!([{"ref": "D200", "input": ""}])), b""),
            (json!({"op": "import", "ref": "F120"}), b"1,=F120*3\n,=SUM(E:E)\n"),
            (apply(json!([{"op": "insertRows", "ref": "2:3"}, {"ref": "A70", "input": "=E1+A1"}])), b""),
            (apply(json!([{"op": "addSheet", "name": "Two"}, {"ref": "Two!A1000", "input": "=Sheet1!A1"}])), b""),
            (apply(json!([{"ref": "A1", "input": "7"}, {"ref": "Two!A1000", "input": ""}])), b""),
            (apply(json!([{"ref": "A1", "input": "=1/0"}])), b""),
        ]
    }

    /// The kept blocks of every write give the digest that a cold restore of
    /// its journal computes from scratch, in both versions; the versions are
    /// different strings and change together.
    #[test]
    fn kept_blocks_equal_a_cold_restore() {
        let mut s = Sessions::default();
        let started = call(&mut s, json!({"op": "create", "clock_ms": "1704067200000", "seed": "7"}), &[]);
        let h = started["ok"]["handle"].as_str().unwrap().to_string();
        let base = started["ok"]["base"].clone();
        let mut deltas = Vec::new();
        let mut last = (digest(&mut s, &h, Value::Null), digest(&mut s, &h, json!(1)));
        // a restored importCsv row takes its file beside it: the other writes here
        for (i, (mut request, file)) in writes().into_iter().filter(|(_, file)| file.is_empty()).enumerate() {
            request["handle"] = json!(h);
            request["clock_ms"] = json!("1704067200000");
            request["seed"] = json!((i + 1).to_string());
            let reply = call(&mut s, request, file);
            assert!(reply["ok"]["refused"].is_null(), "{reply}");
            deltas.push(reply["ok"]["delta"].clone());
            let (v2, v1) = (digest(&mut s, &h, Value::Null), digest(&mut s, &h, json!(1)));
            assert_eq!(digest(&mut s, &h, json!(2)), v2);
            assert_ne!(v1, v2);
            assert_eq!(v1 != last.1, v2 != last.0, "write {i}");
            let cold = call(&mut s, json!({"op": "restore", "base": base, "deltas": deltas}), &[]);
            let c = cold["ok"]["handle"].as_str().unwrap().to_string();
            assert_eq!((digest(&mut s, &c, Value::Null), digest(&mut s, &c, json!(1))), (v2.clone(), v1.clone()), "write {i}");
            call(&mut s, json!({"op": "close", "handle": c}), &[]);
            last = (v2, v1);
        }
    }

    /// Every write, an importCsv and structural writes included, keeps blocks
    /// equal to those of a fresh hash (the debug assertion in `write_cells`),
    /// and the digest equals a rebuild's.
    #[test]
    fn kept_blocks_follow_every_kind_of_write() {
        let mut s = Sessions::default();
        let started = call(&mut s, json!({"op": "create", "clock_ms": "1704067200000", "seed": "7"}), &[]);
        let h = started["ok"]["handle"].as_str().unwrap().to_string();
        for (i, (mut request, file)) in writes().into_iter().enumerate() {
            request["handle"] = json!(h);
            request["clock_ms"] = json!("1704067200000");
            request["seed"] = json!((i + 1).to_string());
            assert!(call(&mut s, request, file)["ok"]["refused"].is_null());
            let kept = digest(&mut s, &h, Value::Null);
            let session = s.books.get_mut(&h).unwrap();
            session.book.kept.blocks = None;
            assert_eq!(digest(&mut s, &h, Value::Null), kept, "write {i}");
        }
    }

    /// Versions 1 and 2 of a fixed workbook, as M8 and DAV-25 decision B define them.
    #[test]
    fn versions_of_a_fixed_workbook() {
        let mut s = Sessions::default();
        let started = call(&mut s, json!({"op": "create", "clock_ms": "1704067200000", "seed": "7"}), &[]);
        let h = started["ok"]["handle"].as_str().unwrap().to_string();
        let empty = (digest(&mut s, &h, json!(1)), digest(&mut s, &h, json!(2)));
        assert_eq!(empty.0, json!({"ok": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}));
        assert_eq!(empty.1, json!({"ok": V2_EMPTY}));
        let entries = json!([{"ref": "A1", "input": "5"}, {"ref": "B64", "input": "=A1*2"}, {"ref": "C65", "input": "'x"},
            {"ref": "A1000", "input": "TRUE"}]);
        call(&mut s, json!({"op": "apply2", "handle": h, "clock_ms": "1704067200000", "seed": "1", "entries": entries}), &[]);
        assert_eq!(digest(&mut s, &h, json!(1)), json!({"ok": V1_FIXED}));
        assert_eq!(digest(&mut s, &h, json!(2)), json!({"ok": V2_FIXED}));
        assert_eq!(digest(&mut s, &h, Value::Null), json!({"ok": V2_FIXED}));
        for bad in [json!(0), json!(3), json!("2"), json!(2.5), json!(true)] {
            assert_eq!(digest(&mut s, &h, bad), json!({"error": "InvalidRequest"}));
        }
    }

    const V2_EMPTY: &str = "e8af7c986f0176e26c3819993a9eb28ac42a7d3275eb9040269e44cd7e2ac906";
    const V1_FIXED: &str = "513bda0b1bbf9ca6d3e8207ae58842b24ecd2a45a7d176e467e565bf5d4c3450";
    const V2_FIXED: &str = "612f3dbcccf81edadb54e7ef00025291c82491e107b4228235dade5e9d567ca0";
}
