"""Two locked business facades. Only book and spec are candidate inputs."""

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TESTS), str(TESTS / "m3")]
from m3.gate import build, run
from m3.lineage import Referee, proof
from m4.referee import a1, check, reference


MODELS = {
    "dcf": {
        "headline": ("enterprise_value", "Going concern enterprise value"),
        "read": ("read_valuation", "read_project_scenarios"),
        "updates": [
            ("set_hurdle_rate", [("discount_rate", "HurdleRate", "n", 100, 145, 1000)]),
            ("select_discount_scenario", [("scenario", "CaseIndex", "p", 0, 11, 1)]),
            ("revise_cash_flows", [
                ("tax_rate", "TaxRate", "n", 241, 340, 1000),
                ("growth_rate", "GrowthRate", "p", 68, 100, 1000)]),
        ],
    },
    "freight-tariff": {
        "headline": ("network_invoice", "Network invoice at quoted tariffs"),
        "read": ("read_network_invoice", "read_lane_quotes"),
        "updates": [
            ("revise_lane_tariffs", [
                ("fuel_rate", "FuelSurcharge", "n", 196, 285, 1000),
                ("handling_fee", "HandlingPerTonne", "p", 1451, 1690, 100)]),
            ("set_invoice_floor", [("minimum_charge", "MinimumCharge", "n", 410, 479, 1)]),
            ("select_fuel_scenario", [("scenario", "CaseIndex", "p", 0, 11, 1)]),
        ],
    },
}
DCF_ARGUMENTS = ("discount_rate", "scenario", "tax_rate", "growth_rate")
DCF_PATHS = (
    ((.1328125, 11, .330, .085), (.125, 9, .281, .070), (.140625, 2, .256, .079)),
    ((.109375, 8, .310, .069), (.1171875, 11, .336, .071), (.140625, 9, .335, .086)),
    ((.140625, 4, .267, .087), (.125, 9, .269, .088), (.1171875, 11, .300, .086)),
)
SELECTED = "selected_scenario"
LINKED = "linked_quote"


def locked(slug):
    directory = TESTS / "fixtures"
    filename = slug + ".json"
    sums = {name: sha for sha, name in (line.split() for line in
            (directory / "SHA256SUMS").read_text().splitlines())}
    data = (directory / filename).read_bytes()
    check(hashlib.sha256(data).hexdigest() == sums[filename], f"{filename}: fixture lock")
    model = json.loads(data)
    book = {k: model[k] for k in ("sheets", "names", "cells")}
    check(len({tuple(row[:3]) for row in book["cells"]}) == len(book["cells"]) >= 10_000,
          f"{slug}: not the full uniquely addressed fixture")
    labels = json.loads((TESTS / "m4" / "labels" / filename).read_text())
    return book, reference(book, labels)


def tool(name, properties, writes, outputs):
    return {"name": name, "description": name.replace("_", " ").capitalize() + ".",
            "inputSchema": {"type": "object", "properties": properties, "required": list(properties),
                            "additionalProperties": False},
            "writes": writes, "outputs": outputs}


def author(slug, seed, deep):
    model = MODELS[slug]
    book, digest = locked(slug)
    rng = random.Random(f"m6:{slug}:{seed}")
    cells = {tuple(x[:3]): x[3] for x in book["cells"]}
    params = {label: addr for label, *addr in digest["p"]}
    kpis = {label: addr for label, *addr in digest["k"]}
    sheets = {name: sid for sid, name in digest["s"]}
    names = dict(digest["n"])
    headline, headline_label = model["headline"]
    labels = {headline: headline_label, SELECTED: "Selected scenario for first exposure",
              LINKED: "Linked desk quote"}
    targets = {alias: kpis[label] for alias, label in labels.items()}
    bindings = {alias: ["k", targets[alias][0], label] for alias, label in labels.items()}
    summaries = {headline: bindings[headline]}
    quotes = {alias: bindings[alias] for alias in (SELECTED, LINKED)}
    tools = [tool(name, {}, {}, outputs) for name, outputs in zip(model["read"], (summaries, quotes))]
    stages = [{"call": None, "edits": book["cells"]}]
    rounds = [[] for _ in range(3 if deep else 1)]
    for name, fields in model["updates"]:
        properties, writes = {}, {}
        calls = [({}, []) for _ in rounds]
        for arg, label, kind, low, high, scale in fields:
            addr = params[label]
            sheet, coord = names[label].split("!")
            check(addr == [sheets[sheet], *a1(coord)] and not cells[tuple(addr)].startswith("="),
                  f"{slug}/{label}: expected a unique named scalar literal")
            writes[arg] = ["n", label, 0, 0] if kind == "n" else ["p", addr[0], label]
            properties[arg] = {"type": "integer" if scale == 1 else "number",
                               "minimum": low / scale, "maximum": high / scale}
            if slug == "dcf":
                path = DCF_PATHS[seed % len(DCF_PATHS)]
                values = [row[DCF_ARGUMENTS.index(arg)] for row in path[:len(rounds)]]
            else:
                choices = [n for n in range(low, high + 1) if n / scale != float(cells[tuple(addr)])
                           and (scale == 1 or n % scale)]
                values = [n if scale == 1 else n / scale for n in rng.sample(choices, len(rounds))]
            for (args, edits), value in zip(calls, values, strict=True):
                args[arg] = value
                edits.append([*addr, str(args[arg])])
        outputs = {SELECTED: bindings[SELECTED]} if "scenario" in properties else summaries
        tools.append(tool(name, properties, writes, outputs))
        for steps, (args, edits) in zip(rounds, calls, strict=True):
            steps.append({"call": [name, args], "edits": edits})
    for steps in rounds:
        stages.extend(steps)
    hidden, = set(kpis) - set(labels.values())
    return {"id": slug, "book": book, "spec": {"tools": tools}, "stages": stages,
            "undeclared_kpi": hidden}, targets


def prepare(seed, deep=False):
    exe = build("release", "oracle")
    cases = []
    for slug in MODELS:
        case, targets = author(slug, seed, deep)
        book, stages = case["book"], case["stages"]
        scenario = {"sheets": book["sheets"], "names": book["names"],
                    "steps": [{"cells": s["edits"], "targets": list(targets.values())} for s in stages]}
        tool_outputs = {t["name"]: t["outputs"] for t in case["spec"]["tools"]}
        last_tx = {}
        for tx, (stage, snapshot) in enumerate(zip(stages, run(exe, scenario), strict=True), 1):
            referee = Referee(scenario, snapshot)
            last_tx.update((tuple(row[:3]), tx) for row in stage["edits"])
            values = {alias: referee.cell(tuple(addr))[1] for alias, addr in targets.items()}
            check(all(v[0] == "number" for v in values.values()), f"{slug}/tx{tx}: nonnumeric KPI")
            stage["values"] = values
            stage["trace"] = {k: proof(referee, targets[k], last_tx) for k in (SELECTED, LINKED)}
            for k, trace in stage["trace"].items():
                root, = [n for n in trace["nodes"] if n["cell"] == trace["target"]]
                check(root["value"] == values[k] and len(root["reads"]) == 2,
                      f"{slug}/{k}: expected selector and selected cross-sheet cell")
            if stage["call"]:
                name, args = stage["call"]
                previous = stages[tx - 2]
                check(any(values[k] != previous["values"][k] for k in tool_outputs[name]),
                      f"{slug}/tx{tx}: business operation has no oracle signal")
                if "scenario" in args:
                    roots = [next(n["reads"] for n in s["trace"][SELECTED]["nodes"]
                                  if n["cell"] == targets[SELECTED]) for s in (stage, previous)]
                    check(len({tuple(a) for reads in roots for a in reads}) == 3,
                          f"{slug}/tx{tx}: active dynamic target did not change")
        cases.append(case)
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=6001)
    parser.add_argument("--deep", action="store_true")
    args = parser.parse_args()
    for case in prepare(args.seed, args.deep):
        print(f'{case["id"]}: oracle OK; {len(case["book"]["cells"])} cells, '
              f'{len(case["stages"])} committed stages')
