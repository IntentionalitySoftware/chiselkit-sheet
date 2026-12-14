"""M11 agent step (docs/contracts/m11.md §6): describe, traceCell and verifyIntegrity on M4 fixtures
built through the Worker equal engine-core's own answers on the same tabs, names and batches
(crates/diff-harness/m11/reference, built like the Worker without exact_tokens); BudgetUnverified; a tampered formula is flagged."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from harness import ROOT, Failures, build, details, same_up_to_ulps, cell_ref, col_name, ctx, session, short
from structure import Book

FIXTURES = ["dcf", "freight-tariff", "saas-cohort"]
REFERENCE_DIR = ROOT / "crates/diff-harness/m11/reference"


def reference_binary():
    if os.environ.get("M11_REFERENCE"):
        return Path(os.environ["M11_REFERENCE"])
    target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
    subprocess.run(["cargo", "build", "--quiet", "--release", "--locked", "--manifest-path", REFERENCE_DIR / "Cargo.toml"],
                   check=True, env={**os.environ, "CARGO_TARGET_DIR": str(target)})
    return target / "release/m11-reference"


class Native:
    def __init__(self, book):
        self.proc = subprocess.Popen([reference_binary()], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.proc.stdin.write(json.dumps(book) + "\n")
        self.proc.stdin.flush()
        assert json.loads(self.proc.stdout.readline()) == {"ready": True}

    def ask(self, request):
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def hosted_fixture(bridge, data, batches):
    book = Book(bridge)
    tabs = dict(data["sheets"])
    setup = []
    if tabs.get(1) != "Sheet1":
        setup.append({"op": "renameSheet", "sheet": "Sheet1", "name": tabs[1]})
    for sid, name in data["sheets"]:
        if sid != 1:
            setup.append({"op": "addSheet", "name": name, "id": sid})
    for name, definition in data["names"]:
        setup.append({"op": "defineName", "name": name, "scope": None, "definition": "=" + definition})
    done = book.apply(setup)
    if not done.ok:
        raise RuntimeError(f"setup {done.describe()}")
    for batch in batches:
        done = book.apply([{"ref": cell_ref(tabs[s], r, c), "input": text} for s, r, c, text in batch])
        if not done.ok:
            raise RuntimeError(f"cells {done.describe()}")
    return book


def compare_fixture(failures, bridge, name, tamper=None):
    data = json.loads((ROOT / f"tests/fixtures/{name}.json").read_text())
    cells = [list(c) for c in data["cells"]]
    batches = [cells[i:i + 500] for i in range(0, len(cells), 500)]
    if tamper:
        batches.append([tamper])
    label = name + (" tampered" if tamper else "")
    try:
        book = hosted_fixture(bridge, data, batches)
    except RuntimeError as error:
        failures.append(f"{label}: {error}")
        return
    native = Native({"sheets": data["sheets"], "names": data["names"], "batches": batches})
    try:
        if not tamper:
            want = native.ask({"describe": 4000})
            got = book.call("describe", {})
            failures.check(f"{label}: engine-core describes the fixture in 4,000 bytes", "ok" in want, want)
            failures.expect(f"{label}: describe (default budget 4,000) is engine-core's catalogue",
                            got.value.get("catalogue") if got.ok else got.describe(), want.get("ok"))
            small = book.call("describe", {"budget": 10})
            want = native.ask({"describe": 10})
            failures.expect(f"{label}: describe over budget is BudgetUnverified", small.code, "BudgetUnverified")
            failures.expect(f"{label}: engine-core refuses budget 10 the same way", (want.get("error") or {}).get("code"),
                            "BudgetUnverified")
            bound = (want.get("error") or {}).get("upper_bound_bytes")
            failures.expect(f"{label}: BudgetUnverified details", details(small), {"budget": 10, "upperBoundBytes": bound})
            if isinstance(bound, int):
                exact = book.call("describe", {"budget": bound})
                failures.expect(f"{label}: describe retried at upperBoundBytes",
                                exact.value.get("catalogue") if exact.ok else exact.describe(),
                                native.ask({"describe": bound}).get("ok"))
                under = book.call("describe", {"budget": bound - 1})
                failures.expect(f"{label}: describe one byte under", under.code, "BudgetUnverified")
            for target in data["targets"][:6]:
                sid, row, col = target
                tab = dict(data["sheets"])[sid]
                got = book.call("traceCell", {"ref": cell_ref(tab, row, col)})
                want = native.ask({"trace": target})
                proof = got.value.get("proof") if got.ok else got.describe()
                if not same_up_to_ulps(proof, want.get("ok", want)):
                    failures.expect(f"{label}: traceCell {tab}!{col_name(col)}{row} (values within 1,024 ulps)", proof, want.get("ok", want))
        got = book.call("verifyIntegrity", {})
        want = native.ask({"integrity": True})
        flags = got.value.get("flags") if got.ok else got.describe()
        if not same_up_to_ulps(flags, want.get("ok", want)):
            failures.expect(f"{label}: verifyIntegrity (values within 1,024 ulps)", flags, want.get("ok", want))
        if tamper and got.ok:
            flagged = [f for f in got.value["flags"] if f.get("kind") == "FormulaOverrideDetected"
                       and tamper[:3] in [list(c) for c in f.get("cells", [])]]
            failures.check(f"{label}: the overridden formula is flagged", flagged, short(got.value["flags"]))
        if not tamper:
            failures.expect(f"{label}: an untampered fixture has no flags", got.value.get("flags") if got.ok else None, [])
    finally:
        native.close()


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        bridge, server = session(Path(tmp))
        try:
            for name in FIXTURES:
                compare_fixture(failures, bridge, name)
            data = json.loads((ROOT / "tests/fixtures/dcf.json").read_text())
            column = [c for c in data["cells"] if c[0] == 3 and c[3].startswith("=")]
            victim = column[len(column) // 2]
            compare_fixture(failures, bridge, "dcf", tamper=[victim[0], victim[1], victim[2], "12345"])
            book = Book(bridge)
            for budget in (0, 100001, 1.5, "10"):
                failures.expect(f"describe budget {budget!r}", book.call("describe", {"budget": budget}).code, "InvalidRequest")
            failures.expect("traceCell of a range", book.call("traceCell", {"ref": "A1:B2"}).code, "NotSingleCell")
            failures.expect("traceCell of a missing tab", book.call("traceCell", {"ref": "Nope!A1"}).code, "MissingSheet")
            bridge.observer.merge_into(failures)
        finally:
            server.stop()
    return failures.report("agent")


if __name__ == "__main__":
    sys.exit(main())
