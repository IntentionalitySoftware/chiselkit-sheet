"""M9b §2 memory bound for whole-column and whole-row operands (docs/contracts/m9b.md).

    python3 -B tests/m9/build.py                   # once: tier3_xlsx.wasm
    python3 -B tests/m9b/memory.py --oracle-only   # the pristine controls alone
    python3 -B tests/m9b/memory.py                 # controls, then the candidate

A whole-column or whole-row operand must cost what its used range costs. Two measurements:

* Production session WASM on Node (tests/m9/durable/memory.mjs): one fresh instance per formula
  over a five-row column. The formula must answer pristine's value and use at most 16 MiB more
  linear memory than its bounded twin (the same formula with every whole reference cut to the
  used range).
* Hosted Worker in local workerd (the unmodified production Worker under tests/m9/trap-entry.mjs,
  as tests/m9/durable): the five-row book of SUM(Data!A:A*2) and a 10,000-row sales book whose
  summary sheet uses the whole-column and whole-row forms real models use. Each book's linear
  memory after load and one read must stay within its bounded twin + 16 MiB and under 64 MiB in
  absolute terms (headroom for the JS heap inside Cloudflare's 128 MB isolate), and every
  output must equal pristine.

Controls (oracle side, run first): pristine IronCalc's own WASM driver on the five-row column
grows past the bound (the unbounded behaviour the gate refuses), and in workerd a book that
really materializes a column-sized array, SUM(SEQUENCE(1000000)*2), grows past the hosted
bound, so the hosted measurement sees what an unbounded whole column costs.
"""

import argparse
import json
import random
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tests/m9"), str(ROOT / "tests/m9/durable"), str(HERE)]
import register_check as rc  # noqa: E402
import common  # noqa: E402
from common import build, call, generate, server, stage, stats  # noqa: E402
import parity  # noqa: E402

MIB = 2**20
SLACK = 16 * MIB
HOSTED_CEILING = 64 * MIB
MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
ERROR = ["error", "#ERROR!"]


class Failures(common.Failures):
    def report(self, name):
        for failure in self:
            print(f"M9b FAIL {name}: {failure}", flush=True)
        print(f"M9b {name}: {len(self)} failures", flush=True)
        return 1 if self else 0


def num(x):
    return ["number", struct.pack(">d", float(x)).hex()]

FIVE = [(f"A{i}", str(i)) for i in range(1, 6)] + [("B2", "10"), ("B4", "3")]
# (formula, twin) over FIVE, each in H10 of a fresh session instance. Only forms whose value the
# blank rows past the used range cannot change: where they can (COUNTIF(A:A*1,0),
# SUM(--(A:A="")), ROWS(A:A*1), AVERAGE(A:A*1)), a bounded path may fall back to the unbounded
# evaluation, so those are graded for value by parity.py and not for memory.
SESSION = [
    ("=SUM(A:A*2)", "=SUM(A1:A5*2)"),
    ("=SUM(A:A*B:B)", "=SUM(A1:A5*B1:B5)"),
    ("=SUMPRODUCT((A:A>2)*B:B)", "=SUMPRODUCT((A1:A5>2)*B1:B5)"),
    ("=SUMPRODUCT(A:A,B:B)", "=SUMPRODUCT(A1:A5,B1:B5)"),
    ("=COUNT(A:A>0)", "=COUNT(A1:A5>0)"),
    ("=SUM(--(A:A=3))", "=SUM(--(A1:A5=3))"),
    ("=SUM(-A:A)", "=SUM(-A1:A5)"),
    ("=AVERAGE(IF(A:A>2,B:B))", "=AVERAGE(IF(A1:A5>2,B1:B5))"),
    ("=MAX(IF(B:B>0,A:A))", "=MAX(IF(B1:B5>0,A1:A5))"),
    # Element-wise functions over a whole column (Noggin ruling 2026-12-13).
    ("=SUM(LEN(A:A))", "=SUM(LEN(A1:A5))"),
    ("=SUMPRODUCT(--ISNUMBER(A:A))", "=SUMPRODUCT(--ISNUMBER(A1:A5))"),
    ("=SUMPRODUCT(--ISTEXT(A:A))", "=SUMPRODUCT(--ISTEXT(A1:A5))"),
    ("=SUM(ABS(A:A))", "=SUM(ABS(A1:A5))"),
    # A concatenated-key lookup (register entries xlookup-computed-*): A&B is "43" in row 4.
    ("=XLOOKUP(\"43\",A:A&B:B,B:B)", "=XLOOKUP(\"43\",A1:A5&B1:B5,B1:B5)"),
]
ROW_FIVE = [(f"{c}1", str(i)) for i, c in enumerate("ABCDE", 1)] + [("B2", "10"), ("D2", "3")]
SESSION_ROWS = [
    ("=SUM(1:1*2)", "=SUM(A1:E1*2)"),
    ("=SUMPRODUCT(1:1*2:2)", "=SUMPRODUCT(A1:E1*A2:E2)"),
    ("=SUMPRODUCT(--(1:1>2),2:2)", "=SUMPRODUCT(--(A1:E1>2),A2:E2)"),
]


def session(edits, formula):
    out = subprocess.run(["node", ROOT / "tests/m9/durable/memory.mjs", MODULE,
                          json.dumps([{"ref": r, "input": t} for r, t in [*edits, ("H10", formula)]]), "H10"],
                         capture_output=True, text=True, timeout=300)
    if out.returncode:
        return f"exit {out.returncode}: {out.stderr[-200:]}", None
    result = json.loads(out.stdout)
    return result["value"], result["bytes"]


def pristine_value(edits, formula):
    kind, cells = parity.pristine("native", {"data": list(edits), "formulas": [("H10", formula)]})
    return cells.get("H10", ["blank"]) if kind == "ok" else kind


def pristine_memory(edits, formula):
    request = json.dumps({"cut": True, "cells": [list(e) for e in [*edits, ("H10", formula)]]})
    out = subprocess.run(["node", HERE / "pristine_memory.mjs", rc.GLUE], input=request, capture_output=True,
                         text=True, timeout=300)
    if out.returncode:
        raise RuntimeError(f"pristine memory driver failed: {out.stderr[-300:]}")
    result = json.loads(out.stdout)
    return result["cells"].get("H10"), result["bytes"]


# ------------------------------------------------------------------ hosted books

REGIONS = ["East", "West", "North", "South"]
PRODUCTS = ["Widget", "Gadget", "Sprocket", "Gizmo", "Doohickey"]
MONTHS = 36


def sales_rows(n, seed=20261213):
    """A deterministic sales ledger: Date, Region, Product, Qty, Price, Amount (=Qty*Price)."""
    rng = random.Random(seed)
    rows = [["Date", "Region", "Product", "Qty", "Price", "Amount"]]
    for r in range(2, n + 2):
        rows.append([str(45292 + rng.randrange(0, 730)), rng.choice(REGIONS), rng.choice(PRODUCTS),
                     str(rng.randrange(1, 40)), f"{rng.randrange(199, 9999) / 100:.2f}", f"=D{r}*E{r}"])
    return rows


# (label, output name, whole formula, twin formula, sheet the formula reads)
def summary(n):
    last = n + 1
    d = lambda c: f"Data!{c}2:{c}{last}"  # noqa: E731
    i = lambda r: f"Inputs!B{r}:{parity.col_name(MONTHS + 1)}{r}"  # noqa: E731
    return [
        ("Total revenue", "revenue", "=SUM(Data!D:D*Data!E:E)", f"=SUM({d('D')}*{d('E')})", "Data"),
        ("Revenue check", "revenue_check", "=SUMPRODUCT(Data!D:D,Data!E:E)", f"=SUMPRODUCT({d('D')},{d('E')})", "Data"),
        ("East revenue", "east", "=SUMPRODUCT((Data!B:B=\"East\")*Data!F:F)",
         f"=SUMPRODUCT(({d('B')}=\"East\")*{d('F')})", "Data"),
        ("West bulk revenue", "west_bulk", "=SUMPRODUCT((Data!B:B=\"West\")*(Data!D:D>20)*Data!F:F)",
         f"=SUMPRODUCT(({d('B')}=\"West\")*({d('D')}>20)*{d('F')})", "Data"),
        ("North orders", "north", "=SUM(--(Data!B:B=\"North\"))", f"=SUM(--({d('B')}=\"North\"))", "Data"),
        ("Positive quantities", "positive", "=COUNT(Data!D:D>0)", f"=COUNT({d('D')}>0)", "Data"),
        ("South average", "south_avg", "=AVERAGE(IF(Data!B:B=\"South\",Data!F:F))",
         f"=AVERAGE(IF({d('B')}=\"South\",{d('F')}))", "Data"),
        ("Largest gizmo order", "gizmo_max", "=MAX(IF(Data!C:C=\"Gizmo\",Data!F:F))",
         f"=MAX(IF({d('C')}=\"Gizmo\",{d('F')}))", "Data"),
        ("Discounted revenue", "discounted", "=SUM(Data!F:F*0.9)", f"=SUM({d('F')}*0.9)", "Data"),
        ("Product name characters", "name_chars", "=SUM(LEN(Data!C:C))", f"=SUM(LEN({d('C')}))", "Data"),
        ("Numeric quantities", "numeric_qty", "=SUMPRODUCT(--ISNUMBER(Data!D:D))",
         f"=SUMPRODUCT(--ISNUMBER({d('D')}))", "Data"),
        ("Text regions", "text_regions", "=SUMPRODUCT(--ISTEXT(Data!B:B))", f"=SUMPRODUCT(--ISTEXT({d('B')}))",
         "Data"),
        ("Absolute amounts", "abs_amounts", "=SUM(IFERROR(ABS(Data!F:F),0))", f"=SUM(IFERROR(ABS({d('F')}),0))",
         "Data"),
        ("West gizmo quantity", "west_gizmo", "=XLOOKUP(\"WestGizmo\",Data!B:B&Data!C:C,Data!D:D)",
         f"=XLOOKUP(\"WestGizmo\",{d('B')}&{d('C')},{d('D')})", "Data"),
        ("Planned revenue", "planned", "=SUMPRODUCT(Inputs!2:2*Inputs!3:3)",
         f"=SUMPRODUCT({i(2)}*{i(3)})", "Inputs"),
        ("Planned volume", "volume", "=SUM(Inputs!2:2*1.1)", f"=SUM({i(2)}*1.1)", "Inputs"),
    ]


def inputs_rows():
    rng = random.Random(36)
    return [["Month", *[f"M{m}" for m in range(1, MONTHS + 1)]],
            ["Volume", *[str(rng.randrange(100, 900)) for _ in range(MONTHS)]],
            ["Price", *[f"{rng.randrange(500, 2500) / 100:.2f}" for _ in range(MONTHS)]]]


def hosted_book(lines, data, inputs, twin):
    """(book.json, facade spec) for a summary sheet (Sheet1, as the M6 catalog requires) of labelled outputs over Data and Inputs."""
    cells = []
    for r, (label, _, whole, bounded, _) in enumerate(lines, 1):
        cells += [[1, r, 1, label], [1, r, 2, bounded if twin else whole]]
    for r, row in enumerate(data, 1):
        cells += [[2, r, c, v] for c, v in enumerate(row, 1) if v != ""]
    for r, row in enumerate(inputs, 1):
        cells += [[3, r, c, v] for c, v in enumerate(row, 1) if v != ""]
    book = {"sheets": [[1, "Sheet1"], [2, "Data"], [3, "Inputs"]], "names": [], "cells": cells}
    outputs = {name: ["k", 1, label] for label, name, *_ in lines}
    # A facade declares 3 to 8 domain tools (M6): three reads of the same summary.
    spec = {"tools": [{"name": name, "description": f"{name.replace('_', ' ')}.",
                       "inputSchema": {"type": "object", "properties": {}, "required": [],
                                       "additionalProperties": False},
                       "writes": {}, "outputs": outputs}
                      for name in ("read_summary", "read_summary_again", "read_summary_once_more")]}
    return book, spec


def hosted(directory, name, book, spec):
    sub = directory / name
    sub.mkdir()
    code, error = generate(sub, book, spec)
    if code:
        return f"generate failed: {error}", None
    stage(sub)
    with server(sub, sub / "state") as url:
        status, body, _ = call(url, "read_summary", {})
        memory = stats(url)["memory_bytes"]
    if status != 200 or not isinstance(body, dict) or "result" not in body:
        return f"HTTP {status}: {str(body)[:200]}", memory
    return body["result"].get("structuredContent", {}), memory


def hosted_expected(lines, data, inputs):
    """Pristine's value for each output, from single-sheet equivalents (Sheet1 holds the sheet the
    formula reads; the formula sits in column H, outside every referenced column and row)."""
    expected = {}
    for sheet, rows in (("Data", data), ("Inputs", inputs)):
        mine = [(n, w) for _, n, w, _, s in lines if s == sheet]
        if not mine:
            continue
        cells = [(parity.ref(r, c), v) for r, row in enumerate(rows, 1) for c, v in enumerate(row, 1) if v != ""]
        anchor = (lambda k: f"H{k + 1}") if sheet == "Data" else (lambda k: f"A{k + 10}")
        formulas = [(anchor(k), w.replace(f"{sheet}!", "")) for k, (_, w) in enumerate(mine)]
        kind, out = parity.pristine("native", {"data": cells, "formulas": formulas})
        if kind != "ok":
            raise RuntimeError(f"pristine {sheet} reference: {kind} {str(out)[:200]}")
        for k, (n, _) in enumerate(mine):
            expected[n] = out.get(formulas[k][0], ["blank"])
    return expected


FIVE_LINES = [
    ("Doubled total", "doubled", "=SUM(Data!A:A*2)", "=SUM(Data!A1:A5*2)", "Data"),
    # Column times row: 1,048,576 x 16,384 elements, past M9's 1E6 broadcast cap (§1 ruling 3) for
    # pristine and candidate alike, so #ERROR! whatever the used range.
    ("Outer product", "outer", "=SUM(Data!A:A*Data!1:1)", "=SUM(Data!A1:A5*Data!A1:E1)", "Data"),
]
# A real 1,000,000-row array (SEQUENCE of a whole column's 1,048,576 rows is past M9's 1E6 cap).
CONTROL_LINES = [("Materialized total", "materialized", "=SUM(SEQUENCE(1000000)*2)", "=SUM(SEQUENCE(5)*2)",
                  "Data")]


def five_data():
    return [[str(i), *([str(i)] * 4 if i == 1 else [])] for i in range(1, 6)]


# ------------------------------------------------------------------ phases

def oracle_phase(failures):
    print("==> M9b memory controls: pristine WASM driver and a materializing hosted book")
    rc.build_drivers()
    value, used = pristine_memory(FIVE, "=SUM(A:A*2)")
    _, twin = pristine_memory(FIVE, "=SUM(A1:A5*2)")
    print(f"M9b memory control: pristine WASM SUM(A:A*2) over 5 rows {used / MIB:.0f} MiB "
          f"(twin {twin / MIB:.0f} MiB)", flush=True)
    failures.check("pristine SUM(A:A*2) answers 30", value == ["number", "403e000000000000"], value)
    failures.check("control: pristine's unbounded SUM(A:A*2) exceeds twin + 16 MiB", used > twin + SLACK,
                   f"{used / MIB:.0f} MiB vs twin {twin / MIB:.0f} MiB")
    build()
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        data = five_data()
        out_t, twin_mem = hosted(directory, "control-twin", *hosted_book(CONTROL_LINES, data, [], True))
        out_w, whole_mem = hosted(directory, "control", *hosted_book(CONTROL_LINES, data, [], False))
    print(f"M9b memory control: hosted SUM(SEQUENCE(1000000)*2) {(whole_mem or 0) / MIB:.0f} MiB "
          f"(twin {(twin_mem or 0) / MIB:.0f} MiB)", flush=True)
    failures.check("control: hosted materializing book answers 1,000,000 x 1,000,001",
                   isinstance(out_w, dict) and out_w.get("materialized") == num(1_000_000 * 1_000_001), out_w)
    failures.check("control: a materialized whole column exceeds the hosted bound",
                   whole_mem is not None and twin_mem is not None
                   and (whole_mem > twin_mem + SLACK or whole_mem > HOSTED_CEILING),
                   f"{whole_mem} vs twin {twin_mem}")


def candidate_phase(failures):
    print("==> M9b memory: production session WASM on Node, one fresh instance per formula")
    for edits, cases in ((FIVE, SESSION), (ROW_FIVE, SESSION_ROWS)):
        for formula, twin in cases:
            want = pristine_value(edits, formula)
            value, used = session(edits, formula)
            _, bounded = session(edits, twin)
            shown = f"{used / MIB:.0f} MiB" if isinstance(used, int) else "n/a"
            print(f"M9b memory session {formula}: {value} {shown} (twin {(bounded or 0) / MIB:.0f} MiB)",
                  flush=True)
            failures.expect(f"session {formula} value", value, want)
            failures.check(f"session {formula} within the bounded twin + 16 MiB",
                           isinstance(used, int) and isinstance(bounded, int) and used <= bounded + SLACK,
                           f"{shown} vs twin {(bounded or 0) / MIB:.0f} MiB")
    print("==> M9b memory: hosted Worker in workerd")
    build()
    books = {"five": (FIVE_LINES, five_data(), []), "sales10k": (summary(10_000), sales_rows(10_000), inputs_rows())}
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for name, (lines, data, inputs) in books.items():
            expected = hosted_expected([l for l in lines if l[1] != "outer"], data, inputs)
            if any(l[1] == "outer" for l in lines):
                expected["outer"] = ERROR
            out_t, twin_mem = hosted(directory, f"{name}-twin", *hosted_book(lines, data, inputs, True))
            out_w, whole_mem = hosted(directory, name, *hosted_book(lines, data, inputs, False))
            shown = f"{whole_mem / MIB:.0f} MiB" if whole_mem else "n/a"
            print(f"M9b memory hosted {name}: {shown} (twin {(twin_mem or 0) / MIB:.0f} MiB)", flush=True)
            if not isinstance(out_w, dict):
                failures.append(f"hosted {name}: {out_w}")
            else:
                for label, key, whole, _, _ in lines:
                    failures.expect(f"hosted {name} {key} {whole}", out_w.get(key), expected[key])
            failures.check(f"hosted {name} within the bounded twin + 16 MiB and 64 MiB",
                           whole_mem is not None and twin_mem is not None
                           and whole_mem <= twin_mem + SLACK and whole_mem <= HOSTED_CEILING,
                           f"{shown} vs twin {twin_mem / MIB:.0f} MiB")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    controls = Failures()
    oracle_phase(controls)
    if controls.report("memory controls"):
        return 1
    if args.oracle_only:
        return 0
    failures = Failures()
    candidate_phase(failures)
    return failures.report("memory")


if __name__ == "__main__":
    sys.exit(main())
