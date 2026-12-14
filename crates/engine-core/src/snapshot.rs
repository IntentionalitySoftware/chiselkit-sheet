//! Checkpoints of a committed workbook (M9 §6.1).
//!
//! A checkpoint holds what the committed image is made of: every authored
//! input, the head transaction with its clock and seed, the last transaction
//! that set each address and the overrides. Every committed value is a
//! function of those (M5 recalculates the whole workbook for each
//! transaction), so resuming one on the same schema recomputes the head.
//! The host keeps a checkpoint only when the resumed head reproduces the
//! committed value digest.

use std::collections::BTreeSet;
use std::sync::OnceLock;

use serde::{Deserialize, Serialize};

use crate::{recalc, Key, Workbook, M5};

#[derive(Serialize, Deserialize)]
pub(crate) struct Checkpoint {
    pub(crate) tx_id: u64,
    pub(crate) clock_ms: i64,
    pub(crate) seed: u64,
    /// `(sheet_id, row, column, input)`
    pub(crate) inputs: Vec<(u32, i32, i32, String)>,
    /// `(sheet_id, row, column, tx)`
    pub(crate) last_tx: Vec<(u32, i32, i32, u64)>,
    /// `(sheet_id, row, column)`
    pub(crate) overrides: Vec<(u32, i32, i32)>,
}

impl Workbook {
    /// The checkpoint of the committed head, whose transaction ran with
    /// `clock_ms` and `seed`, as JSON.
    pub fn checkpoint(&self, clock_ms: i64, seed: u64) -> String {
        let id = |sheet: u32| self.ids[sheet as usize];
        let mut last_tx: Vec<_> = self
            .last_tx
            .iter()
            .map(|(&(s, r, c), &tx)| (id(s), r, c, tx))
            .collect();
        last_tx.sort_unstable();
        let checkpoint = Checkpoint {
            tx_id: self.tx_id,
            clock_ms,
            seed,
            inputs: self
                .inputs
                .iter()
                .map(|(&(s, r, c), input)| (id(s), r, c, input.to_string()))
                .collect(),
            last_tx,
            overrides: self
                .overrides
                .iter()
                .map(|&(s, r, c)| (id(s), r, c))
                .collect(),
        };
        serde_json::to_string(&checkpoint).unwrap_or_default()
    }

    /// Moves this workbook, on the checkpoint's schema, to the checkpointed
    /// head: its inputs, transaction and metadata, recalculated with the
    /// head's clock and seed. Returns the head's `(tx, clock_ms, seed)`. On
    /// `Err` the workbook is unusable.
    pub fn resume(&mut self, checkpoint: &str) -> Result<(u64, i64, u64), String> {
        let checkpoint: Checkpoint =
            serde_json::from_str(checkpoint).map_err(|e| format!("checkpoint: {e}"))?;
        let key = |sheet_id: u32, row: i32, col: i32| -> Result<Key, String> {
            let sheet = self
                .index(sheet_id)
                .ok_or(format!("checkpoint: unknown sheet ID {sheet_id}"))?;
            Ok((sheet, row, col))
        };
        let mut target = std::collections::BTreeMap::new();
        for (s, r, c, input) in checkpoint.inputs {
            target.insert(key(s, r, c)?, input);
        }
        let mut last_tx = crate::FxMap::default();
        for (s, r, c, tx) in checkpoint.last_tx {
            last_tx.insert(key(s, r, c)?, tx);
        }
        let mut overrides = BTreeSet::new();
        for (s, r, c) in checkpoint.overrides {
            overrides.insert(key(s, r, c)?);
        }
        let keys: BTreeSet<Key> = self.inputs.keys().chain(target.keys()).copied().collect();
        self.lineage = OnceLock::new();
        let _host = crate::HostScope::install(checkpoint.clock_ms, checkpoint.seed);
        for key in keys {
            let want = target.get(&key).map(String::as_str).unwrap_or("");
            if self.inputs.get(&key).map(|s| &**s).unwrap_or("") != want {
                let (sheet, row, col) = key;
                self.model
                    .set_user_input(sheet, row, col, want.to_string())?;
                self.record_input(key, want);
            }
        }
        self.tx_id = checkpoint.tx_id;
        self.last_tx = last_tx;
        self.overrides = overrides;
        if M5 {
            let host = self.host(checkpoint.clock_ms, checkpoint.seed, self.tx_id);
            recalc::recalculate(&mut self.model, &host);
        } else {
            self.model.evaluate();
        }
        Ok((self.tx_id, checkpoint.clock_ms, checkpoint.seed))
    }
}
