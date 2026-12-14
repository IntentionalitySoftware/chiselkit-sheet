"""M10 E2: the deploy shape (docs/contracts/m10.md §1, §9). The release check
passes on dist/wrangler.json; dist holds the main module and its imports; the
module exports exactly default, Sheets and WorkbookObject; the default fetch
answers 404 to everything; Sheets exposes exactly the contract's methods."""

import subprocess
import sys
import tempfile
from pathlib import Path

from common import DIST, LATER, METHODS, ROOT, Failures, build, session

PATHS = [("GET", "/"), ("POST", "/"), ("GET", "/mcp/dcf/wb_00000000000000000000000000000000"),
         ("POST", "/mcp/dcf/wb_00000000000000000000000000000000"), ("POST", "/mcp/wb_00000000000000000000000000000000"),
         ("PUT", "/sheets/create"), ("DELETE", "/workbook"), ("POST", "/rpc/apply"), ("GET", "/__m9/stats"),
         ("HEAD", "/health"), ("OPTIONS", "/")]


def main():
    failures = Failures()
    build()
    for name in ("sheets.mjs", "wrangler.json", "contract.ts", "contract.json"):
        failures.check(f"dist/{name} exists", (DIST / name).exists())
    rc = subprocess.run([sys.executable, "-B", ROOT / "scripts/check-sheets-deploy.py", DIST / "wrangler.json"]).returncode
    failures.expect("release check on dist/wrangler.json", rc, 0)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            bridge, server = session(Path(tmp))
        except Exception as error:  # noqa: BLE001 (a module workerd cannot load)
            failures.append(f"dist does not run in workerd: {type(error).__name__}: {str(error)[:600]}")
            return failures.report("deploy")
        try:
            probe = bridge.probe()
            failures.expect("module exports", probe.get("exports"), ["Sheets", "WorkbookObject", "default"])
            failures.expect("default export is a fetch handler", probe.get("defaultFetch"), "function")
            failures.check("Sheets is a WorkerEntrypoint", probe.get("sheetsIsEntrypoint") is True)
            failures.check("WorkbookObject is a DurableObject", probe.get("workbookIsDurableObject") is True)
            public = [m for m in probe.get("sheetsMethods", []) if m != "fetch"]
            failures.check("Sheets public methods: M10's plus only later additions (tests/m11/additions.json)",
                           set(METHODS) <= set(public) <= set(METHODS) | set(LATER["methods"]), public)
            for method, path in PATHS:
                reply = bridge.fetch(method, path)
                failures.expect(f"default fetch {method} {path}", reply.get("status"), 404)
        finally:
            server.stop()
    return failures.report("deploy")


if __name__ == "__main__":
    sys.exit(main())
