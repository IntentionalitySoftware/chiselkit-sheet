"""Milestone 5 same-target oracle, reusable tier builds, size and host parity."""

import argparse
import hashlib
import json
import random
import shutil
import tempfile
from pathlib import Path

from build import BUILD, HERE, TIERS, build_candidates, cmd, oracle, output
from corpus import batch, cell, corpus
from xlsx import check_xlsx


def snapshot(result, request):
    # An engine may store a style-only blank after a spill shrinks. That is
    # distinct from an authored formula whose value happens to be blank.
    authored = {}
    for b in request["batches"]:
        for e in b["ops"]:
            if e["op"] == "set":
                authored[e["sheet_id"], e["row"], e["col"]] = e["input"]
    cells = {}
    for c in result["cells"]:
        key = (c["sheet_id"], c["row"], c["col"])
        assert key not in cells, f"duplicate address {key}"
        cells[key] = c["value"]
    return result["sheets"], {k: v for k, v in cells.items() if v != ["blank"] or authored.get(k)}


def check_upstream(cases, scratch):
    glue = oracle()
    requests = scratch / "requests.json"
    requests.write_text(json.dumps([c[2] for c in cases]))
    responses = json.loads(output("node", HERE / "oracle.mjs", glue, requests))
    by_name = {name: snapshot(v, req) for (name, _, req), v in zip(cases, responses, strict=True)}
    for name, row, expected in (
        ("wasm:1", 1, ["text", "browser"]), ("wasm:1", 2, ["boolean", True]),
        ("arith:1", 7, ["number", "3fd3333333333334"]), ("arith:1", 6, ["error", "#DIV/0!"]),
        ("clock:1", 3, ["number", "40e628c8aaaaaaab"]),
        ("clock:2", 3, ["number", "40e6430c12f684be"]),
        ("finance:1", 6, ["number", "3fc39ca6daf49579"]),
    ):
        assert by_name[name][1][1, row, 1] == expected, f"pristine wasm control {name} A{row}"
    zones = by_name["zone-case:1"][1]
    assert zones[1, 1, 1][0] == "number" and zones[1, 1, 1] == zones[1, 2, 1] == zones[1, 3, 1]
    digest = hashlib.sha256(json.dumps(responses, sort_keys=True).encode()).hexdigest()
    print(f"pristine upstream wasm OK: {len(cases)} workbook snapshots, "
          f"{sum(len(v[1]) for v in by_name.values())} typed cells; sha256={digest}", flush=True)
    return by_name, glue


def special(seed):
    rng = random.Random(seed)
    cases = []
    for i, depth in enumerate([30, 48, 63, 64] + [rng.randint(30, 64) for _ in range(8)]):
        formula = "=" + "SUM(" * depth + "B1" + ")" * depth
        chain = rng.randint(2, 28)
        ops = [cell(1, 1, formula)] + [cell(r, 2, f"=B{r + 1}") for r in range(1, chain)]
        ops += [cell(chain, 2, "=A1"), cell(1, 3, "=IF(TRUE,99,A1)")]
        cases.append((f"scc{i}", 0, {"batches": [batch(ops)]}))
    formula = "=" + "SUM(" * 65 + "1" + ")" * 65
    cases.append(("nest65", 0, {"batches": [
        batch([cell(1, 1, "3")]), batch([cell(1, 1, "5"), cell(2, 1, formula)]),
        batch([cell(3, 1, "=A1*2")])]}))
    for name, tier, ref in (("masked-static", 1, "A1"), ("masked-dynamic", 3, 'INDIRECT("A1")')):
        cases.append((name, tier, {"batches": [batch([
            cell(1, 1, f"=IFERROR({ref},7)"), cell(1, 2, "=IFERROR(A1,42)")])]}))
    cases.append(("masked-inactive", 3, {"batches": [batch([
        cell(1, 1, '=IF(FALSE,INDIRECT("A1"),7)'), cell(1, 2, "=IFERROR(A1,42)")])]}))
    for i in range(2):
        cases.append((f"random{i}", 3, {"batches": [batch([
            cell(1, 1, "=RAND()"), cell(2, 1, "=RANDBETWEEN(1,99)"),
            cell(1, 2, "=RANDARRAY(2,2)")], seed=i)]}))
    return cases


def compare(name, request, raw, expected):
    v = json.loads(raw)
    diffs = v["diffs"]
    assert len(diffs) == len(request["batches"]), f"{name}: missing batch outcome"
    if name.startswith("nest"):
        assert all("Ok" in diffs[i] for i in (0, 2)) and "Err" in diffs[1], f"{name}: {diffs}"
        assert "FormulaNestingExceeded" in json.dumps(diffs[1]["Err"]), f"{name}: {diffs[1]}"
        assert [diffs[i]["Ok"]["tx_id"] for i in (0, 2)] == [1, 2], f"{name}: consumed tx"
        assert snapshot(v, request)[1] == {(1, 1, 1): ["number", "4008000000000000"],
                                           (1, 3, 1): ["number", "4018000000000000"]}, name
        return
    assert all("Ok" in d for d in diffs), f"{name}: rejected valid batch {diffs}"
    actual = snapshot(v, request)
    if expected is not None:
        assert actual == expected, f"{name}: wasm mismatch\nactual {actual}\nexpected {expected}"
    elif name.startswith("scc"):
        for op in request["batches"][0]["ops"]:
            value = ["error", "#CIRC!"] if op["col"] != 3 else ["number", "4058c00000000000"]
            assert actual[1][1, op["row"], op["col"]] == value, (name, op, actual)
    elif name.startswith("masked"):
        seven = ["number", "401c000000000000"]
        a, b = (seven, seven) if name == "masked-inactive" else (
            ["error", "#CIRC!"], ["number", "4045000000000000"])
        assert actual[1] == {(1, 1, 1): a, (1, 1, 2): b}, f"{name}: {actual}"
    else:
        assert len(actual[1]) == 6 and all(v[0] == "number" for v in actual[1].values()), name


def host_check(module, requests, scratch, multi_host):
    req = scratch / "requests.json"
    req.write_text(json.dumps(requests))
    raw = output("node", HERE / "host.mjs", module, req)
    if multi_host:
        assert output("bun", HERE / "host.mjs", module, req) == raw, "Node/Bun output differs"
        shutil.copyfile(module, scratch / "engine.wasm")
        for f in ("runner.mjs", "worker.mjs", "config.capnp"):
            shutil.copyfile(HERE / f, scratch / f)
        (scratch / "responses.json").write_text(raw)
        cmd("workerd", "test", scratch / "config.capnp")
    return json.loads(raw)


def main():
    if not __debug__:
        raise SystemExit("run without Python optimization: verification assertions must be enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--artifacts", type=Path, default=BUILD / "wasm", help="tier build OUTPUT directory")
    parser.add_argument("--multi-host", action="store_true", help="also require Bun and workerd")
    parser.add_argument("--seed", type=int, default=105)
    args = parser.parse_args()
    cases = corpus(args.seed)
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        expected, glue = check_upstream(cases, scratch)
        if args.oracle_only:
            return
        out = args.artifacts.resolve()
        out.mkdir(exist_ok=True, parents=True)
        build_candidates(out)
        cases.extend(special(args.seed))
        prior = {}
        for i, tier in enumerate(TIERS):
            module = out / f"{tier}.wasm"
            if tier == "tier3_full":
                cmd("node", HERE / "tz-offsets.mjs", glue, module)
            enabled = [c for c in cases if c[1] <= i]
            responses = host_check(module, [c[2] for c in enabled], scratch, args.multi_host)
            for (name, _, req), raw in zip(enabled, responses, strict=True):
                compare(name, req, raw, expected.get(name))
                if name in prior:
                    assert raw == prior[name], f"{name}: {tier} has different ABI bytes from lower tier"
                prior[name] = raw
            print(f"{tier}: {len(enabled)} snapshots matched; "
                  f"{'Node/Bun/workerd' if args.multi_host else 'Node'}")
            if i == 4:
                check_xlsx(module, scratch, args.seed)


if __name__ == "__main__":
    main()
