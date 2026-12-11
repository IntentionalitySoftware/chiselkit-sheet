#[path = "../../wire.rs"]
mod wire;

use engine_core::{CellValue, Edit, IntegrityFlag, LineageNode, PossibleProof, Workbook};
use engine_store::SqliteStore;
use serde::Serialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{env, hint::black_box, path::Path, time::Instant};

#[derive(Serialize)]
struct NodeFields<'a> {
    cell: wire::Addr,
    value: &'a CellValue,
    formula: Option<&'a str>,
    reads: &'a [wire::Addr],
    last_tx: Option<u64>,
}

#[derive(Serialize)]
struct ProofFields<'a> {
    target: wire::Addr,
    nodes: Vec<NodeFields<'a>>,
}

#[derive(Serialize)]
#[serde(untagged)]
enum Claim {
    Exact(String),
    Declined {
        declined: String,
        possible: PossibleProof,
    },
    Unavailable {
        declined: String,
        possible_error: String,
    },
}

fn main() {
    let s = wire::scenario();
    let args: Vec<_> = env::args().collect();
    let schedule = args.get(3).map(|s| s.as_bytes());
    if let Some(schedule) = schedule {
        assert_eq!(schedule.len(), s.steps.len());
        assert!(schedule.iter().all(|c| b"-tiwv".contains(c)));
    }
    let mut store = args
        .get(2)
        .map(|p| SqliteStore::open(Path::new(p)).unwrap());
    let mut replay = match args.get(1).map(String::as_str) {
        Some("replay") => {
            let rows = store.as_mut().unwrap().load().unwrap();
            assert_eq!(rows.len(), s.steps.len());
            Some(rows.into_iter())
        }
        None | Some("record" | "fixture") => None,
        _ => panic!("unknown mode"),
    };
    let mut book = if s.names.is_empty() {
        Workbook::new().unwrap()
    } else {
        Workbook::with_schema(&s.sheets, &s.names).unwrap()
    };
    for (i, step) in s.steps.into_iter().enumerate() {
        let (ops, clock, seed) = if let Some(rows) = &mut replay {
            let delta = rows.next().unwrap();
            assert_eq!(delta.tx_id, i as u64 + 1);
            (delta.ops, delta.clock_ms, delta.seed)
        } else {
            let mut ops = Vec::new();
            if i == 0 && s.names.is_empty() {
                ops.extend(s.sheets.iter().skip(1).map(|(id, name)| Edit::AddSheet {
                    sheet_id: *id,
                    name: name.clone(),
                }));
            }
            ops.extend(
                step.cells
                    .into_iter()
                    .map(|(sheet_id, row, col, input)| Edit::Set {
                        sheet_id,
                        row,
                        col,
                        input,
                    }),
            );
            (ops, wire::CLOCK, 1)
        };
        let (diff, delta) = book.apply_batch(ops, clock, seed).unwrap();
        assert_eq!(diff.tx_id, i as u64 + 1);
        if let (None, Some(store)) = (&replay, &mut store) {
            store.append(&delta).unwrap();
        }
        let query = schedule.map_or(b't', |s| s[i]);
        if query == b'w' {
            book.verify_integrity().unwrap();
        }
        if replay.is_none() && !step.rejected_after.is_empty() {
            let ops = step
                .rejected_after
                .into_iter()
                .map(|(sheet_id, row, col, input)| Edit::Set {
                    sheet_id,
                    row,
                    col,
                    input,
                })
                .collect();
            assert!(
                book.apply_batch(ops, clock, seed).is_err(),
                "invalid batch committed"
            );
        }
        if query == b'-' {
            println!("null");
            continue;
        }
        if query == b'v' {
            let sheets = book.sheet_catalog();
            let values = || {
                step.targets
                    .iter()
                    .map(|&(id, r, c)| {
                        let i = sheets.iter().position(|&(s, _)| s == id).unwrap();
                        book.cell_value(i as u32, r, c).unwrap()
                    })
                    .collect::<Vec<_>>()
            };
            let before = json!(values());
            let flags = serde_json::to_string(&book.verify_integrity().unwrap()).unwrap();
            assert_eq!(before, json!(values()));
            println!("{}", json!({"values":before, "flags":flags}));
            continue;
        }
        let first_flags = (query == b'i').then(|| book.verify_integrity().unwrap());
        let mut proofs = Vec::new();
        let mut ns = Vec::new();
        for target in step.targets {
            let start = Instant::now();
            let proof = match black_box(book.trace_cell(black_box(target))) {
                Ok(proof) => proof,
                Err(declined) => {
                    ns.push(start.elapsed().as_nanos() as u64);
                    proofs.push(match book.trace_cell_possible(target) {
                        Ok(possible) => Claim::Declined { declined, possible },
                        Err(possible_error) => Claim::Unavailable {
                            declined,
                            possible_error,
                        },
                    });
                    continue;
                }
            };
            let nodes: &[LineageNode] = black_box(proof.nodes.as_ref());
            ns.push(start.elapsed().as_nanos() as u64);
            let bytes = serde_json::to_string(&proof).unwrap();
            let materialized = ProofFields {
                target: proof.target,
                nodes: nodes
                    .iter()
                    .map(|n| NodeFields {
                        cell: n.cell,
                        value: &n.value,
                        formula: n.formula.as_deref(),
                        reads: n.reads.as_ref(),
                        last_tx: n.last_tx,
                    })
                    .collect(),
            };
            assert_eq!(
                bytes,
                serde_json::to_string(&materialized).unwrap(),
                "proof fields differ from wire"
            );
            proofs.push(Claim::Exact(
                if args.get(1).is_some_and(|a| a == "fixture") {
                    format!("{:x}", Sha256::digest(bytes.as_bytes()))
                } else {
                    bytes
                },
            ));
        }
        for invalid in [(0, 1, 1), (1, 0, 1), (1, 1_048_577, 1), (1, 1, 16_385)] {
            assert!(book.trace_cell(invalid).is_err());
            assert!(book.trace_cell_possible(invalid).is_err());
        }
        let flags: Vec<IntegrityFlag> = book.verify_integrity().unwrap();
        let flags = serde_json::to_string(&flags).unwrap();
        if let Some(first) = first_flags {
            assert_eq!(serde_json::to_string(&first).unwrap(), flags);
        }
        assert_eq!(
            flags,
            serde_json::to_string(&book.verify_integrity().unwrap()).unwrap()
        );
        println!("{}", json!({"proofs":proofs,"flags":flags,"ns":ns}));
    }
}
