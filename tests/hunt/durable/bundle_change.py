"""Hunt 2 regression: redeploying a bundle whose book changed bricks every existing workbook object.

Facade::restore refuses a journal whose first row is not this bundle's load, so after any edit to
the authored book (here, only the title text) every method of every existing object, tools/list and
a retry of an acknowledged request_id included, answers HTTP 500 {"code":"InvalidJournal"}. The
refusal is typed, but no contract documents InvalidJournal or what an operator must do (keep the old
bundle, migrate, or discard the workbook), and M7 promises the stored acknowledgement to a repeated
key for the lifetime of the workbook.

Oracle (hunt brief): a bundle change either reproduces the committed values or fails with a typed,
*documented* error.

  python3 -Bu tests/hunt/durable/bundle_change.py          # title edited: FAILS at a87ef43 (undocumented code)
  python3 -Bu tests/hunt/durable/bundle_change.py --twin   # unchanged book, widened tool bound: passes

Needs target/release/engine-facade-cli, facade/worker/dist and workerd (scripts/verify-m6.sh).
"""
import json, shutil, subprocess, sys, tempfile, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tests/m6"))
import host as m6host  # noqa: E402

HOST = {"load": {"clock_ms": 1704067200000, "seed": 73}, "edit": {"clock_ms": 1740787200000, "seed": 227}, "audit": True}


def post(url, method, params):
    request = urllib.request.Request(url + "/mcp/book", method="POST", data=json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
        headers={"accept": "application/json, text/event-stream", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def generate(directory, book, spec):
    (directory / "book.json").write_text(json.dumps(book))
    (directory / "app.facade.json").write_text(json.dumps(spec))
    subprocess.run([ROOT / "target/release/engine-facade-cli", "generate", "--book", directory / "book.json",
                    "--facade", directory / "app.facade.json", "--out", directory / "bundle.json", "--budget", "1000000"],
                   check=True, capture_output=True)


def main():
    book = json.loads((HERE / "skew/book.json").read_text())
    spec = json.loads((HERE / "skew/app.facade.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for name in ("worker.mjs", "facade.wasm"):
            shutil.copy(ROOT / "facade/worker/dist" / name, directory / name)
        generate(directory, book, spec)
        call = {"name": "set_units", "arguments": {"units": 9}, "_meta": {"chiselkit.dev/requestId": 1}}
        with m6host.server(directory, directory / "state", HOST) as url:
            status, acknowledged = post(url, "tools/call", call)
            assert status == 200, acknowledged
        if sys.argv[1:] == ["--twin"]:
            spec["tools"][0]["inputSchema"]["properties"]["units"]["maximum"] = 1000
        else:
            book["cells"][0][3] += " (v2)"
        generate(directory, book, spec)
        with m6host.server(directory, directory / "state", HOST) as url:
            listing = post(url, "tools/list", {})
            status, retry = post(url, "tools/call", call)
    if status == 200:
        assert json.loads(retry)["result"] == json.loads(acknowledged)["result"], "retry changed the stored acknowledgement"
        print("PASS: the redeployed bundle reproduces the stored acknowledgement")
        return
    code = json.loads(retry).get("code")
    documented = any(code and code in p.read_text() for p in (ROOT / "docs/contracts").glob("*.md"))
    assert documented, (f"after the bundle change every request fails (tools/list {listing[0]}, keyed retry {status}) "
                        f"with {retry[:120]}; code {code!r} appears in no docs/contracts file")
    print(f"PASS: documented typed refusal {code}")


if __name__ == "__main__":
    main()
