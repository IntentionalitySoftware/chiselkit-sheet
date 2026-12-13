"""M9 §6.4 deploy shape: two bundles as Text modules, one SQLite Durable Object
class per bundle, routed by /mcp/<bundle>/<workbook>. No text binding exceeds
Cloudflare's 5.1 kB limit. Exactly the production dist/worker.mjs is used."""

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from common import HERE, HOST, WORKER, Failures, build, call, databases, generate, post, server
from m6.scenario import author

TEXT_BINDING_LIMIT = 5_120


def tools(body):
    return sorted(t["name"] for t in body["result"]["tools"]) if isinstance(body, dict) and "result" in body else body


def main():
    failures = Failures()
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        cases = {route: author(slug, 6001, False)[0] for route, slug in (("dcf", "dcf"), ("freight", "freight-tariff"))}
        for slug, case in cases.items():
            code, error = generate(directory, case["book"], case["spec"], out=f"{slug}.bundle.json")
            assert code == 0, error
            failures.check(f"{slug} bundle is larger than a text binding may be",
                           (directory / f"{slug}.bundle.json").stat().st_size > TEXT_BINDING_LIMIT)
        for name in ("worker.mjs", "facade.wasm"):
            shutil.copy(WORKER / "dist" / name, directory / name)
        for name in ("deploy-entry.mjs", "deploy.capnp"):
            shutil.copy(HERE / name, directory / name)
        (directory / "host.json").write_text(json.dumps(HOST, separators=(",", ":")))
        config = (directory / "deploy.capnp").read_text()
        for name in re.findall(r'text = embed "([^"]+)"\)\s*[,\]]', config.split("bindings")[1].split("durableObjectNamespaces")[0]):
            failures.check(f"text binding {name} <= {TEXT_BINDING_LIMIT} bytes",
                           (directory / name).stat().st_size <= TEXT_BINDING_LIMIT)
        state = directory / "state"
        # M6: the facade lists exactly the declared tools and `trace_cell`.
        expected = {slug: sorted([*(t["name"] for t in case["spec"]["tools"]), "trace_cell"])
                    for slug, case in cases.items()}
        for slug, names in expected.items():
            assert sorted([*names, "unexpected_tool"]) != names and [n for n in names if n != "trace_cell"] != names, \
                f"{slug}: the tools/list control must refuse an extra or a missing tool"
        answers = {}
        try:
            with server(directory, state, config="deploy.capnp") as url:
                for slug in cases:
                    status, body, _ = post(url, "tools/list", {}, path=f"/mcp/{slug}/A")
                    failures.expect(f"{slug} tools/list", (status, tools(body)), (200, expected[slug]))
                    reader = cases[slug]["spec"]["tools"][0]["name"]
                    status, body, _ = call(url, reader, {}, path=f"/mcp/{slug}/A")
                    failures.expect(f"{slug} {reader}", status, 200)
                    answers[slug] = body
                for path in ("/mcp/A", "/mcp/nope/A"):
                    status, _, _ = post(url, "tools/list", {}, path=path)
                    failures.expect(f"unrouted {path}", status, 404)
            with server(directory, state, config="deploy.capnp") as url:
                for slug in cases:
                    reader = cases[slug]["spec"]["tools"][0]["name"]
                    status, body, _ = call(url, reader, {}, path=f"/mcp/{slug}/A")
                    failures.expect(f"{slug} after a restart", (status, body), (200, answers[slug]))
            for unique in ("m9-dcf", "m9-freight"):
                failures.expect(f"one SQLite object in {unique}", len(databases(state, unique)), 1)
        except Exception as error:  # a Worker without the factory fails to start
            failures.append(f"the Text-module deployment does not run: {type(error).__name__}: {str(error)[:300]}")
    return failures.report("deploy")


if __name__ == "__main__":
    sys.exit(main())
