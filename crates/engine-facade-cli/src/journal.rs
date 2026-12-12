use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::path::Path;

use engine_core::RowDelta;
use rmcp::model::CallToolResult;
use serde::{Deserialize, Serialize};

#[derive(Deserialize, Serialize)]
struct Receipt {
    request_id: u64,
    result: String,
}

#[derive(Deserialize, Serialize)]
struct Row<D> {
    #[serde(flatten)]
    delta: D,
    #[serde(skip_serializing_if = "Option::is_none")]
    receipt: Option<Receipt>,
}

#[derive(Default)]
pub struct Journal {
    file: Option<File>,
    receipts: HashMap<u64, (u64, String)>,
}

impl Journal {
    pub fn open(path: &Path) -> io::Result<(Self, Vec<RowDelta>)> {
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .append(true)
            .open(path)?;
        file.try_lock()?;
        let mut receipts = HashMap::new();
        let mut deltas = Vec::new();
        let mut reader = BufReader::new(&file);
        let mut end = 0;
        let mut line = Vec::new();
        loop {
            line.clear();
            let n = reader.read_until(b'\n', &mut line)?;
            if n == 0 {
                break;
            }
            if !line.ends_with(b"\n") {
                file.set_len(end)?;
                file.sync_data()?;
                break;
            }
            end += n as u64;
            if line.iter().all(u8::is_ascii_whitespace) {
                continue;
            }
            let row: Row<RowDelta> = serde_json::from_slice(&line)?;
            if let Some(receipt) = row.receipt {
                if receipts
                    .insert(receipt.request_id, (row.delta.tx_id, receipt.result))
                    .is_some()
                {
                    return Err(io::Error::new(
                        io::ErrorKind::InvalidData,
                        "duplicate journal receipt",
                    ));
                }
            }
            deltas.push(row.delta);
        }
        Ok((
            Self {
                file: Some(file),
                receipts,
            },
            deltas,
        ))
    }

    pub fn lookup(&self, id: u64) -> Option<(u64, &str)> {
        self.receipts
            .get(&id)
            .map(|(tx, result)| (*tx, result.as_str()))
    }

    pub fn append(
        &mut self,
        delta: &RowDelta,
        ack: Option<(u64, &CallToolResult)>,
    ) -> io::Result<()> {
        let receipt = ack
            .map(|(request_id, result)| {
                serde_json::to_string(result).map(|result| Receipt { request_id, result })
            })
            .transpose()?;
        let row = Row { delta, receipt };
        if let Some(file) = &mut self.file {
            let mut record = serde_json::to_vec(&row)?;
            record.push(b'\n');
            file.write_all(&record)?;
            file.sync_data()?;
        }
        if let Some(receipt) = row.receipt {
            self.receipts
                .insert(receipt.request_id, (delta.tx_id, receipt.result));
        }
        Ok(())
    }
}
