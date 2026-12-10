//! The pure-data side of a committed batch: the edits, the diff the engine
//! reports and the row delta a store journals. Nothing here holds a model,
//! a database handle or a snapshot of the workbook.

use serde::ser::SerializeSeq;
use serde::{Deserialize, Serialize, Serializer};

use crate::CellValue;

/// One operation of a batch.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Edit {
    /// Appends a sheet with a caller-chosen, unused, nonzero stable ID.
    AddSheet { sheet_id: u32, name: String },
    /// Writes user input to a cell; the empty string clears it.
    Set {
        sheet_id: u32,
        row: i32,
        col: i32,
        input: String,
    },
}

/// The journal entry of one committed batch: its inputs, in the order they
/// were submitted, with the host clock and seed it was evaluated with.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RowDelta {
    pub tx_id: u64,
    pub clock_ms: i64,
    pub seed: u64,
    pub ops: Vec<Edit>,
}

/// A cell whose input was written or whose value moved in a batch.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct CellChange {
    pub sheet_id: u32,
    pub row: i32,
    pub col: i32,
    #[serde(serialize_with = "tagged")]
    pub before: CellValue,
    #[serde(serialize_with = "tagged")]
    pub after: CellValue,
    /// FNV-1a-64 of the authored formula after the batch, lowercase hex.
    pub formula_hash: Option<String>,
}

/// What the recalculation of a batch cost.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct RecalcStats {
    /// Formula cells run, counted where a formula executes.
    pub cells_evaluated: u64,
    /// Whether the whole workbook was evaluated.
    pub full_recalc_fallback: bool,
    /// Why: `"volatile"` or `"spill_shape_change"`, `None` without fallback.
    pub reason: Option<String>,
}

/// What one committed batch changed.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct MutationDiff {
    pub tx_id: u64,
    /// Every distinct cell written by the batch.
    pub changed_inputs: Vec<CellChange>,
    /// Every other cell whose evaluated value moved.
    pub recomputed_dependents: Vec<CellChange>,
    pub stats: RecalcStats,
}

fn tagged<S: Serializer>(value: &CellValue, serializer: S) -> Result<S::Ok, S::Error> {
    value.serialize(serializer)
}

impl Serialize for CellValue {
    /// `["blank"]`, `["number","<16 hex digits of the bits>"]`, `["text",s]`,
    /// `["boolean",b]` or `["error",code]`.
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let len = if matches!(self, CellValue::Blank) {
            1
        } else {
            2
        };
        let mut seq = serializer.serialize_seq(Some(len))?;
        match self {
            CellValue::Blank => seq.serialize_element("blank")?,
            CellValue::Number(n) => {
                seq.serialize_element("number")?;
                seq.serialize_element(&format!("{:016x}", n.to_bits()))?;
            }
            CellValue::Text(s) => {
                seq.serialize_element("text")?;
                seq.serialize_element(s)?;
            }
            CellValue::Boolean(b) => {
                seq.serialize_element("boolean")?;
                seq.serialize_element(b)?;
            }
            CellValue::Error(e) => {
                seq.serialize_element("error")?;
                seq.serialize_element(e)?;
            }
        }
        seq.end()
    }
}

/// FNV-1a-64 of `text`'s UTF-8 bytes, as 16 lowercase hex digits.
pub fn formula_hash(text: &str) -> String {
    let hash = text.bytes().fold(0xcbf2_9ce4_8422_2325u64, |h, byte| {
        (h ^ byte as u64).wrapping_mul(0x0000_0100_0000_01b3)
    });
    format!("{hash:016x}")
}
