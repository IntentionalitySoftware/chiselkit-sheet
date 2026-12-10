"""Independent M2 SQLite inspector. No adapter or workbook code is used here."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory


_SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
_CATALOG = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"


class AuditError(AssertionError):
    pass


def _require(ok, message):
    if not ok:
        raise AuditError(message)


def _schema(db):
    result = []
    for kind, name, table, sql in db.execute(_CATALOG):
        _require(sql is not None and len(sql.encode("utf-8")) <= 1024,
                 "unexpected internal object or oversized schema SQL")
        result.append((kind, name, table, re.findall(r"\w+|\S", sql.lower(), re.ASCII)))
    return result


def _check_schema(db):
    with closing(sqlite3.connect(":memory:")) as canonical:
        canonical.executescript(_SCHEMA)
        _require(_schema(db) == _schema(canonical), "not exactly the tx/op schema")
    for name, value in (("journal_mode", "wal"), ("encoding", "UTF-8"),
                        ("application_id", 0), ("user_version", 0), ("freelist_count", 0)):
        _require(db.execute(f"PRAGMA {name}").fetchone() == (value,), f"unexpected {name}")
    _require(list(db.execute("PRAGMA integrity_check")) == [("ok",)], "SQLite integrity_check failed")
    _require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "orphan op")


def _varint_size(n):
    return min(9, max(1, (n.bit_length() + 6) // 7))


def _record_bytes(values):
    """SQLite record-format header (serial-type varints), then column bytes."""
    header, body = 1, 0
    for v in values:
        if isinstance(v, str):
            size = len(v.encode("utf-8"))
            header += _varint_size(13 + 2 * size)
            body += size
        else:
            header += 1
            if v is not None and v not in (0, 1):
                bits = (v if v >= 0 else ~v).bit_length() + 1
                body += next(width for width in (1, 2, 3, 4, 6, 8) if bits <= width * 8)
    return header + body


def audit(db_path, committed_batches):
    """Read committed WAL state; check it against submissions; return replay from SQL alone."""
    path = Path(db_path).resolve()
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        _check_schema(db)
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        page_count = db.execute("PRAGMA page_count").fetchone()[0]
        _require(path.stat().st_size <= page_size * page_count, "trailing database bytes")

        replay, tx_bytes, op_bytes = [], [], []
        for tx_id, clock, seed in db.execute("SELECT tx_id, clock_ms, seed FROM tx ORDER BY tx_id"):
            _require(tx_id == len(replay) + 1 and seed >= 0, f"invalid tx header: {tx_id}")
            replay.append({"ops": [], "clock_ms": clock, "seed": seed})
            tx_bytes.append(_record_bytes((None, clock, seed)))
            op_bytes.append(0)
        _require(len(replay) == len(committed_batches), "wrong number of committed txs")

        rows = db.execute("SELECT tx_id, seq, kind, sheet_id, row_no, col_no, text "
                          "FROM op ORDER BY tx_id,seq")
        for row in rows:
            tx_id, seq, kind, sheet, r, c, text = row
            ops = replay[tx_id - 1]["ops"]
            where = f"tx {tx_id}, seq {seq}"
            _require(seq == len(ops) and sheet > 0, f"invalid op key at {where}")
            if kind == 0:
                _require(r is not None and c is not None and min(r, c) > 0,
                         f"invalid set at {where}")
                op = {"op": "set", "sheet_id": sheet, "row": r, "col": c, "input": text}
            else:
                _require(kind == 1 and r is None and c is None, f"invalid sheet add at {where}")
                op = {"op": "add_sheet", "sheet_id": sheet, "name": text}
            ops.append(op)
            op_bytes[tx_id - 1] += _record_bytes(row)

        for tx_id, (batch, expected) in enumerate(zip(replay, committed_batches), 1):
            ops = expected["ops"]
            input_bytes = sum(len(op["input" if op["op"] == "set" else "name"].encode("utf-8"))
                              for op in ops)
            payload = tx_bytes[tx_id - 1] + _varint_size(tx_id) + op_bytes[tx_id - 1]
            _require(payload <= 32 + 64 * len(ops) + input_bytes, f"excess row bytes in tx {tx_id}")
            _require(all(batch[k] == expected[k] for k in ("clock_ms", "seed")), f"tx {tx_id} clock/seed")
            _require(len(batch["ops"]) == len(ops), f"tx {tx_id} operation count")
            for seq, (actual, submitted) in enumerate(zip(batch["ops"], ops)):
                _require(actual == submitted, f"tx {tx_id} op {seq} differs from submission")

        catalog = db.execute("SELECT type,name,tbl_name,rootpage,sql FROM sqlite_schema")
        schema_bytes = sum(_record_bytes(row) for row in catalog)
        measured = dict(db.execute("SELECT name, sum(payload) FROM dbstat GROUP BY name"))
        _require(measured == {"sqlite_schema": schema_bytes, "tx": sum(tx_bytes), "op": sum(op_bytes)},
                 "physical B-tree record payload differs from declared rows (including overflow pages)")
        return replay


def reference_write(db_path, batches):
    """Create a separate oracle-first test DB. Never used as the engine adapter."""
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript(_SCHEMA)
        for tx_id, batch in enumerate(batches, 1):
            with db:
                db.execute("INSERT INTO tx VALUES(?,?,?)", (tx_id, batch["clock_ms"], batch["seed"]))
                for seq, op in enumerate(batch["ops"]):
                    if op["op"] == "set":
                        row = (0, op["sheet_id"], op["row"], op["col"], op["input"])
                    elif op["op"] == "add_sheet":
                        row = (1, op["sheet_id"], None, None, op["name"])
                    else:
                        raise ValueError(f"unknown op {op['op']}")
                    db.execute("INSERT INTO op VALUES(?,?,?,?,?,?,?)", (tx_id, seq, *row))


def selftest():
    cell = {"op": "set", "sheet_id": 1, "row": 1, "col": 1, "input": "x"}
    batches = [
        {"clock_ms": -2**63, "seed": 2**63 - 1, "ops": [
            cell, {"op": "add_sheet", "sheet_id": 2, "name": "Données"}, cell,
            dict(cell, sheet_id=2, input="=" + "é" * 6000)]},
        {"clock_ms": 0, "seed": 1, "ops": []},
    ]
    corruptions = (
        ("DELETE FROM op WHERE tx_id=1 AND seq=2", "invalid op key"),
        ("UPDATE tx SET seed=seed-2 WHERE tx_id=1", "clock/seed"),
        ("UPDATE op SET text='y' WHERE tx_id=1 AND seq=0", "differs from submission"),
        ("UPDATE op SET text=printf('%050000d',0) WHERE tx_id=1 AND seq=0", "excess row bytes"),
        ("CREATE TRIGGER shadow AFTER INSERT ON op BEGIN SELECT 1; END", "tx/op schema"),
        ("CREATE TABLE snapshot(data BLOB)", "tx/op schema"),
        ("PRAGMA user_version=42", "unexpected user_version"),
        ("PRAGMA journal_mode=DELETE", "unexpected journal_mode"),
    )
    with TemporaryDirectory() as temp:
        good = Path(temp) / "good.sqlite"
        reference_write(good, batches)
        _require(audit(good, batches) == batches, "reference replay differs")
        wal = Path(temp) / "overlay.sqlite"
        with closing(sqlite3.connect(good)) as db:
            with db:
                db.execute("PRAGMA wal_autocheckpoint=0")
                db.execute("INSERT INTO tx VALUES(3,123,789)")
            wal.write_bytes(good.read_bytes())
            Path(str(wal) + "-wal").write_bytes(Path(str(good) + "-wal").read_bytes())
            extended = batches + [{"clock_ms": 123, "seed": 789, "ops": []}]
            _require(audit(wal, extended) == extended, "uncheckpointed WAL commit lost")
            with db:
                db.execute("DELETE FROM tx WHERE tx_id=3")
        for i, (statement, message) in enumerate(corruptions):
            bad = Path(temp) / f"bad{i}.sqlite"
            bad.write_bytes(good.read_bytes())
            with closing(sqlite3.connect(bad)) as db, db:
                db.execute(statement)
            try:
                audit(bad, batches)
            except AuditError as exc:
                _require(message in str(exc), f"unexpected rejection: {exc}")
            else:
                raise AuditError(f"missed negative control: {statement}")

        with closing(sqlite3.connect(good)) as db, db:
            original = db.execute("SELECT sql FROM sqlite_schema WHERE name='op'").fetchone()[0]
            db.execute("ALTER TABLE op ADD COLUMN shadow BLOB")
            db.execute("UPDATE op SET shadow=zeroblob(65536) WHERE tx_id=1 AND seq=0")
            db.execute("PRAGMA writable_schema=ON")
            db.execute("UPDATE sqlite_schema SET sql=? WHERE name='op'", (original,))
            db.execute("PRAGMA writable_schema=RESET")
        try:
            audit(good, batches)
        except AuditError as exc:
            _require("physical B-tree" in str(exc), f"unexpected rejection: {exc}")
        else:
            raise AuditError("ignored a physical overflow payload invisible to SELECT")
