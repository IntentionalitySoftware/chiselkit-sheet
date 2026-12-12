"""M9 §6.2 version identity: an engine that cannot reproduce a workbook's recorded
value digest refuses it with a typed EngineMismatch until the host migrates; it
never silently changes acknowledged values or rewrites state_commitment.

The skew fixture is a journal, receipt and commitment written by the
milestone-7-verified build (CHIS-81 F1, hunt-durable 3d1982d): under HEAD,
Probe J changes from 24 to "33" and INFO("release") changes."""

import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import tomllib
from pathlib import Path

from common import HERE, HOST, ROOT, Failures, build, call, databases, generate, post, server, stage, tables, typed

FIXTURE = json.loads((HERE / "skew.m7-written.json").read_text())
BOOK = json.loads((HERE / "skew.book.json").read_text())
SPEC = json.loads((HERE / "skew.app.facade.json").read_text())


def release():
    version = tomllib.loads((ROOT / "crates/engine-core/Cargo.toml").read_text())["package"]["version"]
    return f"chiselkit-sheet-{version}"


def probes(body):
    return body["result"]["structuredContent"] if isinstance(body, dict) and "result" in body else body


def seed(db, journal, commitment, receipt):
    """Leave exactly the durable rows of an M7-era object (no identity, snapshot or migration rows)."""
    with sqlite3.connect(db) as handle:
        names = {r[0] for r in handle.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in {n for n in names if not n.startswith("_cf")} - {"journal", "receipts", "state_commitment"}:
            handle.execute(f'DROP TABLE "{name}"')
        handle.execute("DELETE FROM receipts")
        handle.execute("DELETE FROM journal")
        handle.executemany("INSERT INTO journal(seq, delta) VALUES (?, ?)", enumerate(journal, 1))
        handle.execute("CREATE TABLE IF NOT EXISTS state_commitment(digest TEXT NOT NULL)")
        handle.execute("DELETE FROM state_commitment")
        handle.execute("INSERT INTO state_commitment(digest) VALUES (?)", (commitment,))
        handle.execute("INSERT INTO receipts(request_id, tx, result) VALUES (1, 2, ?)", (receipt,))


def main():
    failures = Failures()
    build()
    expected_release = release()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        code, error = generate(directory, BOOK, SPEC)
        assert code == 0, error
        bundle = (directory / "bundle.json").read_bytes()
        if hashlib.sha256(bundle).hexdigest() != FIXTURE["bundle_sha256"]:
            raise SystemExit("M9 durable identity: gate precondition failed: the generator now writes different "
                             "bundle bytes for the skew book, so the fixture is a bundle change; re-record it")
        stage(directory)

        print("==> twin: a journal this build wrote reopens unchanged and records its identity")
        state = directory / "twin"
        with server(directory, state) as url:
            status, written, _ = call(url, "set_units", {"units": 9}, rid=1)
            failures.expect("twin write", status, 200)
        db, = databases(state)
        before = tables(db)
        with server(directory, state) as url:
            status, body, _ = call(url, "read_probes", {})
        after = tables(db)
        failures.expect("twin cold open", (status, probes(body)), (200, probes(written)))
        failures.expect("twin state_commitment", after.get("state_commitment"), before.get("state_commitment"))
        identity = after.get("identity") or []
        failures.check("an `identity(engine, bundle, tx, value_digest)` row", len(identity) == 1, sorted(after))
        if len(identity) == 1:
            engine, bundle_id, tx, digest = identity[0][:4]
            failures.expect("identity.engine", engine, expected_release)
            failures.expect("identity.bundle (SHA-256 of the bundle text)", bundle_id, hashlib.sha256(bundle).hexdigest())
            failures.expect("identity.tx", tx, len(after.get("journal", [])))
            failures.check("identity.value_digest is a 64-hex SHA-256", re.fullmatch(r"[0-9a-f]{64}", str(digest)), digest)
        failures.expect('INFO("release") is the engine release id, not git describe',
                        probes(body).get("probe_b") if isinstance(probes(body), dict) else body,
                        ["text", expected_release])

        print("==> skew: the milestone-7 journal under this engine")
        state = directory / "skew"
        with server(directory, state) as url:
            post(url, "tools/list", {})
        db, = databases(state)
        receipt = json.dumps(FIXTURE["acknowledged"], separators=(",", ":"))
        seed(db, FIXTURE["journal"], FIXTURE["commitment"], receipt)
        durable = tables(db)
        with server(directory, state) as url:
            answers = {"tools/call read_probes": call(url, "read_probes", {}),
                       "tools/list": post(url, "tools/list", {}),
                       "keyed retry of request 1": call(url, "set_units", {"units": 9}, rid=1)}
        for label, (status, body, _) in answers.items():
            failures.check(f"{label}: typed 409 EngineMismatch", typed(status, body, "EngineMismatch"),
                           f"{status} {str(body)[:300]}")
        now = tables(db)
        for table in ("journal", "receipts", "state_commitment"):
            failures.expect(f"{table} untouched by a refused open", now.get(table), durable.get(table))

        print("==> migrate: the host explicitly accepts the new engine")
        stage(directory, {**HOST, "migrate": ["engine"]})
        with server(directory, state) as url:
            status, body, _ = call(url, "read_probes", {})
            failures.expect("open with migrate", status, 200)
            values = probes(body)
            failures.check("migrated values are this engine's (Probe J is the text 33)",
                           isinstance(values, dict) and values.get("probe_j") == ["text", "33"], values)
            status, retry, _ = call(url, "set_units", {"units": 9}, rid=1)
            failures.expect("the old receipt stays readable after migration",
                            retry.get("result") if isinstance(retry, dict) else retry, FIXTURE["acknowledged"])
            status, fresh, _ = call(url, "set_units", {"units": 10}, rid=2)
            failures.expect("a new keyed write after migration", status, 200)
        migrated = tables(db)
        rows = migrated.get("migrations") or []
        failures.check("one `migrations(seq, kind, at_tx, before_digest, after_digest, engine, bundle)` row",
                       len(rows) == 1, sorted(migrated))
        if len(rows) == 1:
            _, kind, at_tx, before_digest, after_digest, engine, _bundle = rows[0][:7]
            failures.expect("migration kind", kind, "engine")
            failures.expect("migration at_tx", at_tx, len(FIXTURE["journal"]))
            failures.expect("migration before_digest", before_digest, FIXTURE["commitment"])
            failures.check("migration after_digest differs", after_digest != before_digest, after_digest)
            failures.expect("migration engine", engine, expected_release)
        failures.expect("journal keeps every original row", (migrated.get("journal") or [])[:len(FIXTURE["journal"])],
                        durable.get("journal"))
        failures.expect("journal stays contiguous", [r[0] for r in migrated.get("journal") or []],
                        list(range(1, len(FIXTURE["journal"]) + 2)))
        stage(directory, HOST)
        with server(directory, state) as url:
            status, body, _ = call(url, "read_probes", {})
        failures.expect("reopen after migration without the flag", status, 200)
    return failures.report("identity")


if __name__ == "__main__":
    sys.exit(main())
