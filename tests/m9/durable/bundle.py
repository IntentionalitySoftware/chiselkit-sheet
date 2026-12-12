"""M9 §6.3 bundle changes: redeploying a changed bundle answers a typed 409
BundleMismatch on every request (tools/list and keyed retries included) until
the host migrates; migration re-applies the committed edits to the new bundle,
keeps receipts and records the migration (CHIS-81 F4, hunt-durable 385fb33)."""

import json
import sys
import tempfile
from pathlib import Path

from common import HERE, HOST, Failures, build, call, databases, generate, post, server, stage, tables, typed

BOOK = json.loads((HERE / "skew.book.json").read_text())
SPEC = json.loads((HERE / "skew.app.facade.json").read_text())


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        assert generate(directory, BOOK, SPEC)[0] == 0
        stage(directory)
        state = directory / "state"
        with server(directory, state) as url:
            status, acknowledged, _ = call(url, "set_units", {"units": 9}, rid=1)
            assert status == 200, acknowledged
            status, second, _ = call(url, "set_units", {"units": 11})
        db, = databases(state)
        durable = tables(db)

        print("==> twin: a spec-only change (a widened bound) is not a bundle mismatch")
        widened = json.loads(json.dumps(SPEC))
        widened["tools"][0]["inputSchema"]["properties"]["units"]["maximum"] = 1000
        assert generate(directory, BOOK, widened)[0] == 0
        with server(directory, state) as url:
            status, retry, _ = call(url, "set_units", {"units": 9}, rid=1)
        failures.expect("twin keyed retry", (status, retry.get("result") if isinstance(retry, dict) else retry),
                        (200, acknowledged["result"]))

        print("==> changed book: typed refusal until migrated")
        book = json.loads(json.dumps(BOOK))
        book["cells"][0][3] += " (v2)"
        assert generate(directory, book, SPEC)[0] == 0
        with server(directory, state) as url:
            answers = {"tools/list": post(url, "tools/list", {}),
                       "read_probes": call(url, "read_probes", {}),
                       "keyed retry of request 1": call(url, "set_units", {"units": 9}, rid=1)}
        for label, (status, body, _) in answers.items():
            failures.check(f"{label}: typed 409 BundleMismatch", typed(status, body, "BundleMismatch"),
                           f"{status} {str(body)[:300]}")
        now = tables(db)
        for table in ("journal", "receipts", "state_commitment"):
            failures.expect(f"{table} untouched by a refused open", now.get(table), durable.get(table))

        print("==> migrate to the new bundle")
        stage(directory, {**HOST, "migrate": ["bundle"]})
        with server(directory, state) as url:
            status, listing, _ = post(url, "tools/list", {})
            failures.expect("tools/list after migrate", status, 200)
            status, retry, _ = call(url, "set_units", {"units": 9}, rid=1)
            failures.expect("receipt of request 1 survives the migration",
                            retry.get("result") if isinstance(retry, dict) else retry, acknowledged["result"])
            status, read, _ = call(url, "read_probes", {})
            values = read.get("result", {}).get("structuredContent") if isinstance(read, dict) else read
            failures.check("the committed edits are re-applied to the new bundle (Probe A = 2 x 11)",
                           isinstance(values, dict) and values.get("probe_a") == ["number", "4036000000000000"], values)
            status, _, _ = call(url, "set_units", {"units": 12}, rid=2)
            failures.expect("a new keyed write after migration", status, 200)
        migrated = tables(db)
        rows = migrated.get("migrations") or []
        failures.check("one migrations row", len(rows) == 1, sorted(migrated))
        if len(rows) == 1:
            failures.expect("migration kind", rows[0][1], "bundle")
            failures.expect("migration at_tx", rows[0][2], 3)
        failures.expect("journal stays contiguous", [r[0] for r in migrated.get("journal") or []], [1, 2, 3, 4])
        stage(directory, HOST)
        with server(directory, state) as url:
            status, _, _ = call(url, "read_probes", {})
        failures.expect("reopen after migration without the flag", status, 200)
    return failures.report("bundle")


if __name__ == "__main__":
    sys.exit(main())
