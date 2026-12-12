"""Additional same-target clock, large-SCC and XLSX admission checks on built artifacts."""

import json
import os
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from build import BUILD, HERE, TIERS, cmd, output
from corpus import batch, cell
from gate import host_check, snapshot
from xlsx import SHEET_XML, write_sheet


def clock_cases():
    for clock in (1711846800000, -1000, -1, 0):
        zones = ("UTC", "America/Los_Angeles", "PST", "+05:30", "Asia/Kolkata", "Bad/Zone")
        formulas = [f'={f}("{zone}")' for zone in zones for f in ("NOW", "TODAY")]
        yield clock, formulas, {"batches": [batch([cell(i, 1, f)
                                                  for i, f in enumerate(formulas, 1)], clock)]}


def clocks(scratch, multi_host, glue):
    cases = list(clock_cases())
    reqs = [req for _, _, req in cases]
    path = scratch / "clocks.json"
    path.write_text(json.dumps(reqs))
    truth = json.loads(output("node", HERE / "oracle.mjs", glue, path))
    truth = [snapshot(v, q)[1] for v, q in zip(truth, reqs, strict=True)]
    modern = truth[0]
    assert modern[1, 3, 1] == modern[1, 5, 1] and modern[1, 5, 1][0] == "number"
    assert modern[1, 7, 1] == modern[1, 9, 1] and modern[1, 7, 1][0] == "number"
    assert modern[1, 11, 1] == ["error", "#VALUE!"]
    assert truth[1][1, 1, 1] == truth[2][1, 1, 1] != truth[3][1, 1, 1]
    failures = []
    for tier in TIERS[3:]:
        replies = host_check(BUILD / "wasm" / f"{tier}.wasm", reqs, scratch, multi_host)
        for (clock, formulas, req), raw, expected in zip(cases, replies, truth, strict=True):
            reply = json.loads(raw)
            assert "Ok" in reply["diffs"][0], (tier, reply["diffs"])
            actual = snapshot(reply, req)[1]
            for key in sorted(actual.keys() | expected.keys()):
                if actual.get(key) != expected.get(key):
                    failures.append(f"{tier} clock={clock} {formulas[key[1]-1]}: "
                                    f"{actual.get(key)} != pristine wasm {expected.get(key)}")
    return failures


def dynamic_loops(scratch, multi_host, glue):
    a = cell(1, 1, '=IFERROR(INDIRECT("A1"),B1)')
    b = cell(1, 2, '=IFERROR(INDIRECT("A1"),7)')
    req = {"batches": [batch([a, b])]}
    cut = {"batches": [batch([cell(1, 1, "=A1"), b])]}
    requests, cuts = [req], [cut]
    sheets = [(91, "High"), (31, "Mid"), (7, "Low")]
    formulas = [cell(1, 1, '=IFERROR(INDIRECT("Mid!A1"),INDIRECT("Low!A1"))', 91),
                cell(1, 1, '=INDIRECT("High!A1")', 31),
                cell(1, 1, '=IFERROR(INDIRECT("Mid!A1"),7)', 7)]
    for order in (sheets, reversed(sheets)):
        add = [dict(op="add_sheet", sheet_id=id_, name=name) for id_, name in order]
        requests.append({"batches": [batch(add + formulas)]})
        cuts.append({"batches": [batch(add + [cell(1, 1, "=A1", id_) for id_, _ in sheets])]})
    path = scratch / "dynamic-cut.json"
    path.write_text(json.dumps(cuts))
    refs = json.loads(output("node", HERE / "oracle.mjs", glue, path))
    expected = [snapshot(ref, q) for ref, q in zip(refs, cuts, strict=True)]
    assert expected[0][1] == {(1, 1, 1): ["error", "#CIRC!"], (1, 1, 2): ["number", "401c000000000000"]}
    assert expected[1][1] == expected[2][1] == {(id_, 1, 1): ["error", "#CIRC!"] for id_, _ in sheets}
    failures = []
    for tier in TIERS[3:]:
        raws = host_check(BUILD / "wasm" / f"{tier}.wasm", requests, scratch, multi_host)
        for name, raw, req, want in zip(("self-loop", "descending tabs", "ascending tabs"),
                                        raws, requests, expected, strict=True):
            actual = snapshot(json.loads(raw), req)
            if actual != want:
                failures.append(f"{tier} dynamic {name}: {actual} != cut pristine wasm {want}")
    return failures


def keyed_chain(scratch, multi_host, glue):
    # First draws of (seed=29, tx=1, sheet=1, row=1..8, col=2) from the M5 draw referee.
    draws = (0.6901545792833684, 0.5138422032477706, 0.9301005654098596, 0.9242368301528496,
             0.7590585034762051, 0.44225553929113826, 0.9683919201094681, 0.9682710030581759)
    cut = [cell(i, 2, f"={v}+B{i+1}") for i, v in enumerate(draws, 1)]
    formulas = [cell(i, 2, f"=RAND()+B{i+1}") for i in range(1, len(draws)+1)]
    unchanged = [[], [cell(1, 5, "=" + "(" * 63 + "1" + ")" * 63)]]
    requests = [{"batches": [batch(formulas + extra, seed=29)]} for extra in unchanged]
    controls = [{"batches": [batch(cut + extra, seed=29)]} for extra in unchanged]
    path = scratch / "draw-cut.json"
    path.write_text(json.dumps(controls))
    refs = json.loads(output("node", HERE / "oracle.mjs", glue, path))
    expected = [snapshot(v, q) for v, q in zip(refs, controls, strict=True)]
    assert expected[0][1][1, 1, 2] == expected[1][1][1, 1, 2] == ["number", "4018c905c9ddc6dc"]
    failures = []
    for tier in TIERS[3:]:
        replies = host_check(BUILD / "wasm" / f"{tier}.wasm", requests, scratch, multi_host)
        for i, (reply, req, want) in enumerate(zip(replies, requests, expected, strict=True)):
            cells = snapshot(json.loads(reply), req)
            if cells != want:
                failures.append(f"{tier} keyed copy-down, extra={i}: B1={cells[1][1, 1, 2]}, "
                                f"want {want[1][1, 1, 2]}")
    return failures


def ring(scratch, multi_host, glue):
    count = 1024
    ops = [cell(i, 1, f"=A{i % count + 1}") for i in range(1, count + 1)]
    controls = [cell(1, 2, "=IF(FALSE,A1,42)"),
                cell(2, 2, "=" + "SUM(" * 64 + "B1" + ")" * 64)]
    ops += controls
    req = {"batches": [batch(ops)]}
    cut = {"batches": [batch([cell(i, 1, f"=A{i}") for i in range(1, count + 1)] + controls)]}
    path = scratch / "ring-cut.json"
    path.write_text(json.dumps([cut]))
    ref, = json.loads(output("node", HERE / "oracle.mjs", glue, path))
    expected = snapshot(ref, cut)
    assert all(expected[1][1, i, 1] == ["error", "#CIRC!"] for i in range(1, count + 1))
    assert expected[1][1, 1, 2] == expected[1][1, 2, 2] == ["number", "4045000000000000"]
    for tier in TIERS:
        raw, = host_check(BUILD / "wasm" / f"{tier}.wasm", [req], scratch, multi_host)
        reply = json.loads(raw)
        assert "Ok" in reply["diffs"][0] and snapshot(reply, req) == expected, tier
    print(f"{count}-member ring and outside IF matched cut pristine wasm on five artifacts")


def xlsx_depth(scratch):
    module = BUILD / "wasm/tier3_xlsx.wasm"
    for depth in (64, 65):
        raw_formula = "(" * depth + "17" + ")" * depth
        source, result = scratch / f"d{depth}.xlsx", scratch / f"out{depth}.xlsx"
        write_sheet(source, f'<sheetData><row r="1"><c r="A1"><f>{raw_formula}</f><v>-1</v>'
                    '</c></row></sheetData>')
        cmd("node", HERE / "roundtrip.mjs", module, source, result,
            *(["--expect-rejected"] if depth == 65 else []))
        if depth == 64:
            with zipfile.ZipFile(result) as archive:
                root = ET.fromstring(archive.read(SHEET_XML))
                assert float(root.findtext('.//{*}c[@r="A1"]/{*}v')) == 17


def main():
    if not __debug__:
        raise RuntimeError("M5 checks require assertions")
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        multi = os.environ.get("M5_MULTI_HOST") == "1"
        glue = BUILD / "oracle-js/m5_upstream_wasm.js"
        ring(scratch, multi, glue)
        failures = (dynamic_loops(scratch, multi, glue) + keyed_chain(scratch, multi, glue)
                    + clocks(scratch, multi, glue))
        for msg in failures:
            print(msg, flush=True)
        xlsx_depth(scratch)
        assert not failures, f"{len(failures)} mismatches against pristine wasm"


if __name__ == "__main__":
    main()
