#!/usr/bin/env python3
"""M10 release check (docs/contracts/m10.md §9): the hosted sessions Worker
deploys with no public route. Fails on any route, custom domain, workers.dev
or preview URL, at the top level or in any env, and on a deploy shape other
than one SQLite Durable Object class bound as WORKBOOKS.

    scripts/check-sheets-deploy.py sheets/worker/dist/wrangler.json
    scripts/check-sheets-deploy.py --self-test
"""

import copy
import json
import sys

ROUTE_KEYS = {"route", "routes", "custom_domain", "custom_domains"}
FORBIDDEN_TOP = {"services", "triggers"}


def walk(value, path="$"):
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.{key}", key, item
            yield from walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from walk(item, f"{path}[{i}]")


def problems(config):
    out = []
    if not isinstance(config, dict):
        return ["the configuration is not a JSON object"]
    for path, key, _ in walk(config):
        if key in ROUTE_KEYS:
            out.append(f"{path}: routes and custom domains are forbidden (the only way in is the Service Binding)")
    if config.get("name") != "chiselkit-sheet":
        out.append(f"name is {config.get('name')!r}, expected 'chiselkit-sheet'")
    if config.get("main") != "sheets.mjs":
        out.append(f"main is {config.get('main')!r}, expected 'sheets.mjs'")
    if not isinstance(config.get("compatibility_date"), str):
        out.append("compatibility_date is not set")
    blocks = [("$", config)]
    envs = config.get("env", {})
    if not isinstance(envs, dict):
        out.append("env is not an object")
        envs = {}
    blocks += [(f"$.env.{name}", block) for name, block in envs.items()]
    for path, block in blocks:
        if not isinstance(block, dict):
            out.append(f"{path} is not an object")
            continue
        for key in ("workers_dev", "preview_urls"):
            if block.get(key) is not False:
                out.append(f"{path}.{key} must be exactly false, got {block.get(key)!r}")
        for key in FORBIDDEN_TOP:
            if key in block:
                out.append(f"{path}.{key} is not allowed")
        objects = block.get("durable_objects", config.get("durable_objects"))
        bindings = objects.get("bindings") if isinstance(objects, dict) else None
        if bindings != [{"name": "WORKBOOKS", "class_name": "WorkbookObject"}]:
            out.append(f"{path}.durable_objects.bindings must be exactly WORKBOOKS -> WorkbookObject, got {bindings!r}")
        for _, key, item in walk(block):
            if key in ("vars", "text_blobs", "data_blobs", "wasm_modules") and isinstance(item, dict) and "HOST" in item:
                out.append(f"{path}: HOST is a test-only binding and must not deploy")
            if key == "name" and item == "HOST":
                out.append(f"{path}: HOST is a test-only binding and must not deploy")
    migrations = config.get("migrations")
    sqlite = [m for m in migrations or [] if isinstance(m, dict) and "WorkbookObject" in (m.get("new_sqlite_classes") or [])]
    legacy = [m for m in migrations or [] if isinstance(m, dict) and "WorkbookObject" in (m.get("new_classes") or [])]
    if not sqlite:
        out.append("no migration lists WorkbookObject in new_sqlite_classes")
    if legacy:
        out.append("WorkbookObject is in new_classes (key-value storage); it must be a SQLite class")
    return out


GOOD = {
    "$schema": "node_modules/wrangler/config-schema.json",
    "name": "chiselkit-sheet",
    "main": "sheets.mjs",
    "compatibility_date": "2026-11-01",
    "workers_dev": False,
    "preview_urls": False,
    "durable_objects": {"bindings": [{"name": "WORKBOOKS", "class_name": "WorkbookObject"}]},
    "migrations": [{"tag": "v1", "new_sqlite_classes": ["WorkbookObject"]}],
}


def self_test():
    assert problems(GOOD) == [], problems(GOOD)
    staged = copy.deepcopy(GOOD)
    staged["env"] = {"staging": {"name": "chiselkit-sheet-staging", "workers_dev": False, "preview_urls": False}}
    assert problems(staged) == [], problems(staged)
    bad = []

    def mutant(label, change):
        config = copy.deepcopy(GOOD)
        change(config)
        bad.append((label, config))

    mutant("route", lambda c: c.update(route="sheets.example.com/*"))
    mutant("routes", lambda c: c.update(routes=[{"pattern": "a.example.com", "zone_name": "example.com"}]))
    mutant("custom domain", lambda c: c.update(routes=[{"pattern": "a.example.com", "custom_domain": True}]))
    mutant("workers_dev true", lambda c: c.update(workers_dev=True))
    mutant("workers_dev missing", lambda c: c.pop("workers_dev"))
    mutant("preview_urls true", lambda c: c.update(preview_urls=True))
    mutant("preview_urls missing", lambda c: c.pop("preview_urls"))
    mutant("env route", lambda c: c.update(env={"staging": {"workers_dev": False, "preview_urls": False,
                                                             "routes": ["x.example.com/*"]}}))
    mutant("env workers_dev", lambda c: c.update(env={"production": {"preview_urls": False}}))
    mutant("nested route", lambda c: c.update(observability={"route": "x"}))
    mutant("legacy class", lambda c: c.update(migrations=[{"tag": "v1", "new_classes": ["WorkbookObject"]}]))
    mutant("no migration", lambda c: c.pop("migrations"))
    mutant("extra DO", lambda c: c["durable_objects"]["bindings"].append({"name": "X", "class_name": "FacadeObject"}))
    mutant("HOST var", lambda c: c.update(vars={"HOST": "{}"}))
    mutant("service binding", lambda c: c.update(services=[{"binding": "X", "service": "y"}]))
    mutant("cron", lambda c: c.update(triggers={"crons": ["* * * * *"]}))
    mutant("wrong main", lambda c: c.update(main="worker.mjs"))
    mutant("wrong name", lambda c: c.update(name="chiselkit-facade"))
    for label, config in bad:
        assert problems(config), f"the release check accepted a config with {label}"
    print(f"Sheets deploy check self-test OK (1 good config, 1 good env, {len(bad)} refused mutants)")


def main(argv):
    if argv == ["--self-test"]:
        self_test()
        return 0
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        with open(argv[0], encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError) as error:
        print(f"M10 release check FAIL: cannot read {argv[0]}: {error}")
        return 1
    found = problems(config)
    for problem in found:
        print(f"M10 release check FAIL: {problem}")
    if not found:
        print(f"M10 release check OK: {argv[0]} has no route, workers.dev or preview URL")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
