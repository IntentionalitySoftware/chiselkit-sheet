"""Deploy the staging harness as chiselkit-staging-sheet on workers.dev (no routes).

usage: python3 tests/cloudflare/deploy.py BUNDLES_DIR STAGE_DIR {host|restart|delete-classes}

Needs CLOUDFLARE_API_TOKEN, CLOUDFLARE_ACCOUNT_ID, a built facade/worker/dist, and
INSPECT_TOKEN_FILE naming a file with the inspection secret. `delete-classes`
deploys a stub with a deleted_classes migration, which drops every object and its data.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests/m6")]
import volatile

NAME = "chiselkit-staging-sheet"
CLASSES = ["FacadeDcf", "FacadeFreight", "FacadeBig"]
WRANGLER = os.environ.get("WRANGLER", "wrangler")


def main():
    bundles, stage, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    config = {"name": NAME, "compatibility_date": "2026-11-01", "workers_dev": True, "preview_urls": False,
              "no_bundle": True, "observability": {"enabled": True}}
    if mode == "delete-classes":
        (stage / "stub.mjs").write_text('export default { fetch() { return new Response("gone", { status: 410 }); } };\n')
        config.update(main="stub.mjs", migrations=[{"tag": "v1", "new_sqlite_classes": CLASSES},
                                                  {"tag": "v2", "deleted_classes": CLASSES}])
    else:
        for f in ("worker.mjs", "facade.wasm"):
            shutil.copy(ROOT / "facade/worker/dist" / f, stage)
        shutil.copy(HERE / "harness.mjs", stage)
        for module, name in (("dcf", "dcf"), ("freight", "freight-tariff"), ("big", "big")):
            shutil.copy(bundles / name / "bundle.json", stage / f"{module}.bundle.txt")
        host = {**(volatile.HOST if mode == "host" else volatile.RESTART), "m7_trace": True}
        config.update(
            main="harness.mjs",
            rules=[{"type": "CompiledWasm", "globs": ["**/*.wasm"], "fallthrough": False},
                   {"type": "Text", "globs": ["**/*.txt"], "fallthrough": False},
                   {"type": "ESModule", "globs": ["**/*.mjs"], "fallthrough": False}],
            durable_objects={"bindings": [{"name": "FACADE_DCF", "class_name": "FacadeDcf"},
                                          {"name": "FACADE_FREIGHT", "class_name": "FacadeFreight"},
                                          {"name": "FACADE_BIG", "class_name": "FacadeBig"}]},
            migrations=[{"tag": "v1", "new_sqlite_classes": CLASSES}],
            vars={"HOST": json.dumps(host, separators=(",", ":"))},
        )
    (stage / "wrangler.json").write_text(json.dumps(config, indent=1))
    secrets = stage / "secrets.json"
    secrets.write_text(json.dumps({"INSPECT_TOKEN": Path(os.environ["INSPECT_TOKEN_FILE"]).read_text().strip()}))
    os.chmod(secrets, 0o600)
    try:
        args = [WRANGLER, "deploy"] + ([] if mode == "delete-classes" else ["--secrets-file", "secrets.json"])
        subprocess.run(args, cwd=stage, check=True)
    finally:
        secrets.unlink()


if __name__ == "__main__":
    main()
