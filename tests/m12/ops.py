"""M12 operations step (docs/contracts/m12.md §8): the release check with M12's rules (production and
staging names, sampling, no traces, logpush or tail consumers) passes on dist/wrangler.json; the
release notes have a section for the build's engine id; and nothing the Worker or workerd logs holds
workbook contents: a marker string is written through every channel (cells, formulas, formats,
tabs, names, CSV and XLSX bytes, actor labels, refused inputs, a trap, an overload, an
EngineMismatch, a fork, a destroy) and must not appear in the log."""

import io
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from harness import (ROOT, Book, Failures, b, build, contract, databases, edit, serving, target_ctx)

MARK = "Qx9CellSecret"
NOTES = ROOT / "sheets/worker/RELEASES.md"


def main_engine():
    """main's engine release id (sheets/worker/build.mjs: chiselkit-sheet-<engine-core version>), or None."""
    main = subprocess.run(["git", "-C", ROOT, "show", "refs/remotes/origin/main:crates/engine-core/Cargo.toml"],
                          capture_output=True, text=True)
    version = re.search(r'^version = "([^"]+)"$', main.stdout, flags=re.M) if main.returncode == 0 else None
    return "chiselkit-sheet-" + version.group(1) if version else None


def release_notes(failures, engine):
    if not failures.check("sheets/worker/RELEASES.md exists", NOTES.exists()):
        return
    text = NOTES.read_text(encoding="utf-8")
    sections = re.findall(r"^## (\S+)\s*$", text, flags=re.M)
    failures.check("release notes have one section per release id", sections and len(sections) == len(set(sections)), sections)
    failures.expect("the newest section is the build's engine", sections[:1], [engine])
    main = main_engine()
    if failures.check("main's engine id is known (origin/main fetched)", main is not None):
        if engine != main:
            failures.check(f"release notes keep a section for main's engine {main}", main in sections, sections)
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        name, _, body = block.partition("\n")
        lines = [line for line in body.splitlines() if line.strip()]
        values = [line for line in lines if re.fullmatch(r"Values: (unchanged|changed)\b.*", line.strip())]
        failures.check(f"release {name.strip()}: one 'Values: unchanged' or 'Values: changed' line", len(values) == 1, lines[:4])
        failures.check(f"release {name.strip()}: says what changed", len(lines) >= 2, lines[:4])


def xlsx_with_marker():
    source = zipfile.ZipFile(ROOT / "tests/m8/fixtures/revenue-v1.xlsx")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "xl/sharedStrings.xml":
                data = data.replace(b"<t>", f"<t>{MARK}".encode(), 1)
            z.writestr(info, data)
    return out.getvalue()


def exercise(failures, bridge, server, state):
    actor = {"kind": "person", "id": "user_m", "label": MARK + "Label"}
    book = Book(bridge)
    writes = [
        [{"ref": "A1", "input": MARK + "Text"}, {"ref": "A2", "input": f'="{MARK}Formula"&A1'},
         {"op": "setFormat", "ref": "A3", "format": f'"{MARK}Fmt"0.00'}, {"ref": "A3", "input": "12.5"}],
        [{"op": "addSheet", "name": MARK[:20] + "Tab"}, {"op": "defineName", "name": MARK + "Name", "scope": None,
                                                         "definition": "=Sheet1!$A$1"}],
        [{"ref": "B1", "input": f'=LEN("{MARK}Len")+1/0'}],
    ]
    for edits in writes:
        done = book.call("apply", {"requestId": book.next_key(), "edits": edits}, actor=actor)
        failures.check("a write carrying the marker", done.ok, done.describe())
    for refused in ([{"ref": "C1", "input": "=SUM(" + MARK}], [{"ref": f"{MARK}!A1", "input": "1"}],
                    [{"ref": "C1", "input": MARK * 3000}], [{"op": "renameSheet", "sheet": MARK, "name": "x"}],
                    [{"op": "setTimeZone", "timeZone": MARK}]):
        book.call("apply", {"requestId": book.next_key(), "edits": refused}, actor=actor)
    book.call("read", {"ref": f"{MARK}!A1"})
    book.call("resolve", {"ref": MARK + "Missing"})
    book.call("importCsv", {"requestId": book.next_key(), "ref": "D1", "bytes": b(f"{MARK}Csv,=1+1\n".encode())}, actor=actor)
    book.call("importCsv", {"requestId": book.next_key(), "ref": "D1", "bytes": b(f'"{MARK}Bad"x\n'.encode())}, actor=actor)
    opened = Book(bridge, create=False)
    opened.call("open", {"format": "xlsx", "bytes": b(xlsx_with_marker())}, actor=actor)
    Book(bridge, create=False).call("open", {"format": "xlsx", "bytes": b(MARK.encode() * 50)}, actor=actor)
    Book(bridge, create=False).call("open", {"format": "csv", "bytes": b(f"{MARK},\xff".encode("latin-1"))}, actor=actor)
    bridge.call("fork", book.ctx(actor=actor), {"requestId": 1, "target": target_ctx(actor=actor)})
    book.call("describe", {})
    book.call("traceCell", {"ref": "A2"})
    book.call("verifyIntegrity", {})
    book.call("export", {})
    book.call("changesSince", {"tx": "0"})
    bridge.control("armTrap", 0)
    book.call("apply", {"requestId": book.next_key(), "edits": [{"ref": "E1", "input": MARK + "Trap"}]}, actor=actor)
    bridge.control("armOverload", 2)
    book.call("apply", {"requestId": book.next_key(), "edits": [{"ref": "E2", "input": MARK + "Overload"}]}, actor=actor)
    book.call("read", {"ref": "A1:B3", "formulas": True})
    gone = Book(bridge)
    gone.apply([{"ref": "A1", "input": MARK + "Gone"}])
    gone.call("destroy", {})
    gone.apply([{"ref": "A1", "input": MARK + "AfterDestroy"}])
    return book


def main():
    failures = Failures()
    build()
    spec = contract() or {}
    check = subprocess.run([sys.executable, "-B", ROOT / "scripts/check-sheets-deploy.py", "--m12",
                            ROOT / "sheets/worker/dist/wrangler.json"], capture_output=True, text=True)
    failures.check("M12 release check on dist/wrangler.json", check.returncode == 0, (check.stdout + check.stderr)[-800:])
    release_notes(failures, spec.get("engine"))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        directory, state, log = tmp / "run", tmp / "state", tmp / "run/workerd.log"
        with serving(directory, state=state) as (bridge, server):
            with failures.guard("exercise"):
                book = exercise(failures, bridge, server, state)
        with serving(directory, state=state, fresh=False) as (bridge, server):
            cold = Book(bridge, book.id, create=False).call("read", {"ref": "A1"})
            failures.check("control: the marked workbook reopens cold before its digest is corrupted", cold.ok, cold.describe())
        # An EngineMismatch on the marked workbook: corrupt its recorded digest, then call it.
        for path in databases(state):
            try:
                edit(path, lambda db: db.execute("UPDATE identity SET value_digest = ?", ("0" * 64,)))
            except Exception:  # noqa: BLE001 (objects without an identity table)
                pass
        with serving(directory, state=state, fresh=False) as (bridge, server):
            mismatch = book.bridge = bridge
            seen = Book(bridge, book.id, create=False).call("read", {"ref": "A1"})
            failures.expect("a corrupted digest answers EngineMismatch", seen.code, "EngineMismatch")
            del mismatch
        text = log.read_text(errors="replace") if log.exists() else ""
        failures.check("control: the Worker's console reaches the scanned log", "m12-hook: instance 1" in text, text[-300:])
        hits = [line for line in text.splitlines() if MARK in line or MARK.lower() in line.lower()]
        failures.check("no workbook contents in the logs", not hits, hits[:3])
        encoded = [line for line in text.splitlines() if json.dumps(MARK)[1:-1] in line or MARK.encode().hex() in line]
        failures.check("no encoded workbook contents in the logs", not encoded, encoded[:3])
    return failures.report("ops")


if __name__ == "__main__":
    sys.exit(main())
