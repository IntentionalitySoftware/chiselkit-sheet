"""M12 oracle-side controls (docs/contracts/m12.md §13): every checker the candidate steps use must
catch a synthetic bad answer, with no candidate involved: the release check's M12 mutants, the M10
and M11 contract checks accepting exactly M12's additions, the M12 contract check, the diffLimit cut
rule, the populated-cell count, the release-notes check, the time-zone expectations, the import
file generators, and the M12 instance hook's memory reading (in Node, on a module that grows)."""

import copy
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from harness import ADDITIONS, M12_LIMITS, M12_METHODS, M12_WRITES, ROOT, Failures, Grid, L, load_m11_module

HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def release_check(failures):
    run = subprocess.run([sys.executable, "-B", ROOT / "scripts/check-sheets-deploy.py", "--self-test"], capture_output=True, text=True)
    failures.check("the release check's self-test (M10 and M12 mutants)", run.returncode == 0, run.stdout + run.stderr)


def earlier_contracts(failures):
    import contract as m12_contract
    m10_contract = load("m10_contract", ROOT / "tests/m10/contract.py")
    m11_contract = load_m11_module("contract")
    base = {"methods": {m: {"write": m in M12_WRITES, "input": {"type": "object"},
                            "output": {"type": "object", "additionalProperties": False},
                            "errors": sorted(m12_contract.NEW_CODES.get(m, set()) | {"InvalidContext"})}
                        for m in M12_METHODS},
            "limits": dict(M12_LIMITS),
            "errors": {c: {"retryable": c in m12_contract.RETRYABLE, "description": c}
                       for c in set().union(*m12_contract.NEW_CODES.values()) | {"Conflict", "InvalidStructure", "FormatAreaExceeded",
                                                                                 "ChangesUnavailable", "BudgetUnverified"}}}

    def m10_problems(spec):
        return [p for p in m10_contract.json_problems(spec, None)
                if p.startswith("methods are") or ".write is" in p or p.startswith("limits are")]

    def m11_problems(spec):
        return [p for p in m11_contract.problems(spec) if p.startswith(("methods", "limits")) or ".write is" in p]

    failures.expect("control: M10's contract check accepts M12's additions", m10_problems(base), [])
    failures.expect("control: M11's contract check accepts M12's additions", m11_problems(base), [])
    failures.expect("control: M12's contract check accepts its own good spec", m12_contract.problems(base), [])
    mutants = (("an unlisted method", lambda s: s["methods"].__setitem__("sortRange", s["methods"]["stats"])),
               ("an unlisted limit", lambda s: s["limits"].__setitem__("maxRows", 5)),
               ("a changed M12 limit", lambda s: s["limits"].__setitem__("maxCells", 1)),
               ("fork not a write", lambda s: s["methods"]["fork"].__setitem__("write", False)))
    for label, mutate in mutants:
        bad = copy.deepcopy(base)
        mutate(bad)
        failures.check(f"control: M10's contract check refuses {label}", m10_problems(bad))
        failures.check(f"control: M11's contract check refuses {label}", m11_problems(bad))
        failures.check(f"control: M12's contract check refuses {label}", m12_contract.problems(bad))
    bad = copy.deepcopy(base)
    bad["methods"]["importCsv"]["errors"].append("RequestTooLarge")
    failures.check("control: M12's contract check refuses importCsv listing RequestTooLarge", m12_contract.problems(bad))
    bad = copy.deepcopy(base)
    bad["methods"]["open"]["errors"].remove("ImportTooLarge")
    failures.check("control: M12's contract check refuses open without ImportTooLarge", m12_contract.problems(bad))


def diff_rule(failures):
    import diff
    cell = {"sheet_id": 1, "row": 1, "col": 1}
    full = {"tx": "5", "diff": {"tx_id": "5", "changed_inputs": [cell] * 2, "recomputed_dependents": [cell] * 3},
            "previous": [], "changes": {"tx": "5", "structure": [], "cells": [cell] * 4}}
    want = diff.expected(full, 4)
    failures.expect("control: at diffLimit 4 the 4-cell change set stays", want["changes"]["cells"], [cell] * 4)
    failures.expect("control: at diffLimit 4 the 5-entry diff is cut", want["diff"], None)
    failures.expect("control: counts", want["counts"], {"inputs": 2, "recomputed": 3, "cells": 4})
    failures.expect("control: truncated", want.get("truncated"), True)
    none = diff.expected(full, 5)
    failures.check("control: at diffLimit 5 nothing is cut", "truncated" not in none and none["diff"] is not None)
    cut = diff.expected(full, 3)
    failures.expect("control: at diffLimit 3 the change set is cut", (cut["changes"]["cells"], cut["changes"].get("truncated")),
                    (None, True))
    failures_inner = Failures()

    class R:
        def __init__(self, value):
            self.ok, self.value = True, value

        def describe(self):
            return "r"

    wrong = copy.deepcopy(want)
    wrong["counts"]["cells"] = 5
    diff.compare(failures_inner, "x", R(wrong), R(full), 4)
    failures.check("control: compare catches wrong counts", failures_inner)
    failures_inner = Failures()
    sloppy = copy.deepcopy(full)
    sloppy["counts"] = want["counts"]
    diff.compare(failures_inner, "x", R(sloppy), R(full), 4)
    failures.check("control: compare catches an uncut diff", failures_inner)


def counts(failures):
    from harness import populated_counts
    n = ["number", "3ff0000000000000"]
    grid = Grid([[1, "Sheet1"]], [], {
        (1, 1, 1): (n, "=SEQUENCE(3)", "General", "1", (3, 1)), (1, 2, 1): (n, None, "General", "1", None),
        (1, 3, 1): (n, None, "General", "1", None), (1, 1, 2): (["blank"], None, "0.00", "", None),
        (1, 1, 3): (["text", "x"], None, "General", "x", None), (1, 1, 4): (["blank"], "=C5", "General", "0", None)})
    failures.expect("control: populated counts (spill children excluded, formatted blank and blank formula included)",
                    populated_counts(grid), (4, 2))
    grid.cells[(1, 2, 1)] = (n, None, "0%", "100%", None)
    failures.expect("control: a spill child with a format of its own counts", populated_counts(grid), (5, 2))


def notes(failures):
    import ops
    main = ops.main_engine() or "chiselkit-sheet-0.0.0"
    good = ("# Releases\n\n## chiselkit-sheet-0.12.0\nValues: unchanged\nAdds fork.\n\n## chiselkit-sheet-0.11.0\n"
            f"Values: changed\nFormats.\n\n## {main}\nValues: unchanged\nM10.\n")
    for label, text, engine, ok in (("good notes", good, "chiselkit-sheet-0.12.0", True),
                                    ("a stale newest section", good, "chiselkit-sheet-0.13.0", False),
                                    ("no Values line", good.replace("Values: unchanged\n", ""), "chiselkit-sheet-0.12.0", False),
                                    ("a duplicate section", good + "## chiselkit-sheet-0.12.0\nValues: changed\nx\n",
                                     "chiselkit-sheet-0.12.0", False),
                                    ("a bare section", good.replace("Adds fork.\n", ""), "chiselkit-sheet-0.12.0", False),
                                    ("no section for main's engine", good.split(f"\n## {main}")[0] + "\n", "chiselkit-sheet-0.12.0",
                                     False),
                                    ("main's engine alone", f"## {main}\nValues: unchanged\nM10.\n", main, True)):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "RELEASES.md"
            path.write_text(text)
            saved, ops.NOTES = ops.NOTES, path
            inner = Failures()
            ops.release_notes(inner, engine)
            ops.NOTES = saved
        failures.check(f"control: release notes check on {label}", (not inner) == ok, list(inner))


def generators(failures):
    import random
    import imports
    data, cells, formulas = imports.sized_csv(2000, 500, 60000, random.Random(1))
    failures.expect("control: sized_csv size", len(data), 60000)
    failures.expect("control: sized_csv counts", (cells, formulas), (2000, 500))
    small = imports.xlsx([[1, "=A1*2"], [-1, 3]], ["alpha"])
    with zipfile.ZipFile(io.BytesIO(small)) as z:
        failures.check("control: the XLSX generator writes sheet1", b"<f>A1*2</f>" in z.read("xl/worksheets/sheet1.xml"))
    liar = imports.lie_about_size(imports.xlsx([], huge_xml=(b"<row/>" * 100, 100)), "xl/worksheets/sheet1.xml", 4096)
    with zipfile.ZipFile(io.BytesIO(liar)) as z:
        failures.expect("control: the lying XLSX declares 4096 bytes", z.getinfo("xl/worksheets/sheet1.xml").file_size, 4096)
    failures.expect("control: parse", imports.parse(b'a,"b,""c"""\r\nd\n\ne'), [["a", 'b,"c"'], ["d"], [""], ["e"]])
    failures.check("control: the expansion limit exceeds the byte limit", L["maxImportExpandedBytes"] >= L["maxImportBytes"])


def tz(failures):
    import timezone
    timezone.controls(failures)


HOOK = """
const { stats } = await import(process.argv[1]);
// (module (memory (export "memory") 1) (func (export "grow") (param i32) (result i32) local.get 0 memory.grow))
const bytes = new Uint8Array([0,97,115,109,1,0,0,0,1,6,1,96,1,127,1,127,3,2,1,0,5,3,1,0,1,7,17,2,6,109,101,109,111,114,121,2,0,4,103,114,111,119,0,0,10,8,1,6,0,32,0,64,0,11]);
const instance = new WebAssembly.Instance(new WebAssembly.Module(bytes), {});
instance.exports.grow(15);
console.log(JSON.stringify(stats));
"""


def hook(failures):
    run = subprocess.run(["node", "--input-type=module", "-e", HOOK, str(HERE / "patch.mjs")], capture_output=True, text=True)
    try:
        stats = json.loads(run.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        failures.append(f"control: the instance hook did not run: {run.stdout[-300:]} {run.stderr[-600:]}")
        return
    failures.expect("control: the instance hook reads memory after a call", (stats.get("memoryPeak"), stats.get("calls")),
                    (16 * 65536, 1))


def main():
    failures = Failures()
    for label, check in (("release check", release_check), ("earlier contracts", earlier_contracts), ("diff rule", diff_rule),
                         ("counts", counts), ("notes", notes), ("generators", generators), ("time zones", tz), ("hook", hook)):
        with failures.guard(label):
            check(failures)
    failures.check("control: additions list four methods", ADDITIONS["methods"] == ["fork", "importCsv", "stats", "digest"])
    return failures.report("controls")


if __name__ == "__main__":
    sys.exit(main())
