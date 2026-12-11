"""Restart the real DO on every SQLite commit boundary of one keyed update."""

import shutil
import sqlite3
import struct
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from session import (check_digest, do_session, exact, expected_deltas, fixture, journals,
                     require, rows, volatile)
from session_policy import receipt


def wal_snapshot(file):
    """Read exactly the published WAL, excluding any stale or uncommitted tail."""
    shm = Path(str(file) + "-shm")
    wal = Path(str(file) + "-wal")
    require(wal.is_file() and shm.is_file(), "need live WAL and shared-memory index")
    with shm.open("rb") as index:
        head = index.read(96)
        require(len(head) == 96 and head[:48] == head[48:] and head[12] == 1
                and int.from_bytes(head[:4], sys.byteorder) == 3007000,
                "unsupported or changing SQLite WAL-index header")
        frames = int.from_bytes(head[16:20], sys.byteorder)
        if not frames:
            return b"", 0
        with wal.open("rb") as stream:
            header = stream.read(32)
            require(len(header) == 32, "short WAL header")
            magic, version, page = struct.unpack_from(">III", header)
            require(magic in (0x377F0682, 0x377F0683) and version == 3007000
                    and 512 <= page <= 65536 and page & (page - 1) == 0
                    and head[32:40] == header[16:24], "unsupported WAL format/generation")
            data = stream.read(frames * (page + 24))
        index.seek(0)
        require(index.read(96) == head and len(data) == frames * (page + 24),
                "WAL changed or truncated during capture")
    return header + data, frames


def commit_prefixes(baseline, final):
    old, first = baseline
    wal, last = final
    require(last > first and wal.startswith(old), "no observable WAL commit or WAL rewound under pin")
    size = 24 + struct.unpack_from(">I", wal, 8)[0]

    def committed(frame):
        return struct.unpack_from(">I", wal, 32 + (frame - 1) * size + 4)[0] != 0

    require((first == 0 or committed(first)) and committed(last),
            "published WAL head not at a commit boundary")
    for frame in [first, *(i for i in range(first + 1, last + 1) if committed(i))]:
        yield frame, wal[:32 + frame * size] if frame else b""


def materialize(file, main, wal, frame):
    file.parent.mkdir(parents=True)
    file.write_bytes(main)
    if wal:
        Path(str(file) + "-wal").write_bytes(wal)
    with closing(sqlite3.connect(file)) as db:
        # SQLite checks frame checksums and salts. Silent recovery of a shorter WAL is a failure.
        status, recovered, written = db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        require((status, recovered, written) == (0, frame, frame),
                f"SQLite did not recover all {frame} frames: {(status, recovered, written)}")
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "damaged prefix")
        require(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0),
                "could not materialize recovered database")


def atomic(directory):
    fixture(directory, "do")
    state = directory / "state"
    with do_session(directory, volatile.HOST, None) as client:
        client.initialize()
        (file, _), = journals(state)
        with closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)) as pin:
            require(pin.execute("PRAGMA journal_mode").fetchone() == ("wal",), "requires SQLite WAL")
            pin.execute("BEGIN")
            require(pin.execute("SELECT seq FROM journal").fetchall() == [(1,)], "expected load")
            base = file.read_bytes()
            before = wal_snapshot(file)
            result, original = receipt(client, 101)
            exact(result, volatile.values(volatile.HOST["edit"], 2, 15), "original keyed update")
            final = wal_snapshot(file)
            require(pin.execute("SELECT seq FROM journal").fetchall() == [(1,)], "lost reader pin")
    def deltas(directory):
        return [{k: r[k] for k in ("tx_id", "clock_ms", "seed", "ops")} for r in rows(directory, "do")]

    committed = deltas(directory)
    require([r["tx_id"] for r in committed] == [1, 2], "one keyed update must append once")
    initial = committed[:1]
    prefixes = list(commit_prefixes(before, final))
    print(f"workerd WAL frames {before[1]}..{final[1]}; "
          f"restarting on committed prefixes {[f for f, _ in prefixes]}")
    for frame, wal in prefixes:
        with tempfile.TemporaryDirectory() as name:
            fresh = Path(name)
            for artifact in ("bundle.json", "worker.mjs", "facade.wasm"):
                shutil.copyfile(directory / artifact, fresh / artifact)
            materialize(fresh / "state" / file.relative_to(state), base, wal, frame)
            prior = deltas(fresh)
            require(prior == initial or prior == committed, f"unexpected journal at frame {frame}")
            has_row = prior == committed
            if frame in (before[1], final[1]):
                require(has_row == (frame == final[1]), f"wrong endpoint state at frame {frame}")
            with do_session(fresh, volatile.RESTART, None) as client:
                client.initialize()
                reply, raw = receipt(client, 401)
            after = deltas(fresh)
            if has_row:
                require(after == prior and raw == original,
                        f"atomicity at WAL frame {frame}: committed journal tx 2 but retry "
                        f"did not reuse its exact receipt (txs {[r['tx_id'] for r in after]})")
                host = volatile.HOST["edit"]
            else:
                expected = expected_deltas([{"edits": volatile.BOOK["cells"]},
                                            {"edits": [[1, 9, 5, "9"]]}], volatile.RESTART)[1]
                require(len(after) == 2 and after[:1] == initial,
                        f"atomicity at WAL frame {frame}: no recorded edit, but retry did not apply once")
                exact({k: after[1][k] for k in expected}, expected, f"new edit at frame {frame}")
                host = volatile.RESTART["edit"]
            exact(reply, volatile.values(host, 2, 15), f"retry at frame {frame}")
            check_digest(fresh, host, 2, 9)
            print(f"frame {frame}: {'retained original' if has_row else 'fresh application'} OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        atomic(Path(tmp))
