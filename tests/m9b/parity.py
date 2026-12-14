"""M9b whole-column and whole-row operands (docs/contracts/m9b.md §1): value parity with pristine.

    python3 -B tests/m9/build.py                  # once: m8-native and tier3_xlsx.wasm
    python3 -B tests/m9b/parity.py --oracle-only  # the generator's controls on pristine alone
    python3 -B tests/m9b/parity.py                # every case on native and WASM vs pristine

Random sparse books (mixed numbers, text, "", booleans, errors, blanks inside the used range,
spills that extend the used range, a cell on the sheet's last row or column) carry whole-column
and whole-row operator expressions inside the functions real models wrap them in. Every cell a
formula writes (its value and its spill) must equal pristine IronCalc with the M9 oracle-side cut
(crates/diff-harness/m9, cut = true) on the same target: m8-native against the native driver and
the production tier3_xlsx.wasm on Node against the pristine WASM driver.

The cases where the virtual blank rows past the used range change the answer (COUNTIF(A:A*1,0),
SUM(--(A:A="")), AVERAGE(A:A*1), ROWS(A:A*1), ...) are fixed cases and a large share of the
generated ones. The oracle phase proves they discriminate: the "naive clip" control evaluates
each book with every whole-column or whole-row reference cut to the used range and must
disagree with pristine on every fixed virtual-blank case and on at least a quarter of the
generated books.
"""

import argparse
import json
import os
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tests/m9"))
import register_check as rc  # noqa: E402

SHEET_ROWS, SHEET_COLS = 1_048_576, 16_384
CEILING = 30.0  # the M9 hang ceiling: parity is not a speed target
WORKERS = max(1, min(4, os.cpu_count() or 1))
BLANK = ["blank"]
BATCH = 500  # the session API's edits per apply
READ = 10_000  # the session API's cells per read
ERROR = ["error", "#ERROR!"]


def col_name(c):
    s = ""
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def ref(row, col):
    return f"{col_name(col)}{row}"


def address(text):
    return rc.address(text)


# ------------------------------------------------------------------ books
# A book: {"kind": "col"|"row", "data": [(ref, input)], "formulas": [(anchor, formula)],
#          "note": str}. Column books keep data in A:D and formulas in row 1 of H, K, N, ...
# (3 columns apart, so 2-column FILTER spills never meet). Row books keep data in rows 1:4
# and formulas in column A of rows 7, 10, 13, ...

COL_DATA = 4
ROW_DATA = 4
FIRST_FORMULA = 8


def anchors(kind, n):
    if kind == "col":
        return [ref(1, FIRST_FORMULA + 3 * i) for i in range(n)]
    return [ref(FIRST_FORMULA - 1 + 3 * i, 1) for i in range(n)]


def book(kind, data, formulas, note=""):
    return {"kind": kind, "data": list(data), "formulas": list(zip(anchors(kind, len(formulas)), formulas)),
            "note": note}


def line(kind, index):
    """The whole column (col books) or whole row (row books) of data line `index` (1-based)."""
    return f"{col_name(index)}:{col_name(index)}" if kind == "col" else f"{index}:{index}"


def at(kind, index, pos):
    return ref(pos, index) if kind == "col" else ref(index, pos)


# The fixed cases: (id, kind, data, formulas, virtual): `virtual` marks a case whose answer
# depends on the blank rows past the used range, so the naive clip must get it wrong.
FIVE = [("A1", "1"), ("A2", "2"), ("A3", "3"), ("A4", "4"), ("A5", "5")]
# Text keys in A, amounts in B, blanks inside the used range, "" from a formula, a boolean.
CLEAN = [("A1", "East"), ("B1", "10"), ("A2", "West"), ("B2", "20"), ("A4", "East"), ("B4", "2.5"),
         ("A5", "x"), ("B5", "TRUE"), ("A6", "=\"\""), ("B6", "-4"), ("A7", "0"), ("B7", "7"), ("A9", "West")]
# The same with a header row and errors, as real sheets have them.
MIXED = [("A1", "Region"), ("B1", "Amount"), *[(r[0] + str(int(r[1:]) + 1), v) for r, v in CLEAN],
         ("A11", "=NA()"), ("B11", "=1/0")]
ROW5 = [("A1", "1"), ("B1", "2"), ("C1", "3"), ("D1", "4"), ("E1", "5")]
FIXED = [
    ("sum-times-2", "col", FIVE, ["=SUM(A:A*2)", "=SUM(Sheet1!A:A*2)", "=SUM($A:$A*2)"], False),
    ("sum-product", "col", FIVE + [("B2", "10"), ("B4", "3")], ["=SUM(A:A*B:B)", "=SUMPRODUCT(A:A*B:B)",
                                                                  "=SUMPRODUCT((A:A>2)*B:B)"], False),
    ("sumproduct-text", "col", CLEAN, ["=SUMPRODUCT((A:A=\"East\")*B:B)", "=SUMPRODUCT((A:A=\"West\")*B:B)",
                                       "=SUMPRODUCT(--(A:A=\"x\"),B:B)", "=SUM(IFERROR((A:A=\"East\")*B:B,0))"],
     False),
    ("count-compare", "col", CLEAN, ["=COUNT(B:B>0)", "=COUNT(B:B*1)", "=SUM(--(B:B>0))"], False),
    # COUNTIF over an array: pristine answers #VALUE! (Excel refuses the formula); still graded.
    ("countif-zero", "col", FIVE, ["=COUNTIF(A:A*1,0)", "=SUM(--(A:A*1=0))", "=COUNTA(A:A*1)"], True),
    ("blank-equals", "col", CLEAN, ["=SUM(--(A:A=\"\"))", "=SUM(--(B:B=0))", "=SUMPRODUCT(--(A:A<>\"\"))"], True),
    ("rows-of-result", "col", FIVE, ["=ROWS(A:A*1)", "=ROWS(A:A>0)", "=COLUMNS(A:B*1)", "=ROWS(-A:A)"], True),
    ("average-min", "col", FIVE, ["=AVERAGE(A:A*1)", "=MIN(A:A*2)", "=MAX(-A:A)", "=SUM(A:A+1)"], True),
    ("average-if", "col", CLEAN, ["=AVERAGE(IF(A:A=\"East\",B:B))", "=MAX(IF(A:A=\"West\",B:B))",
                                  "=SUM(IF(ISNUMBER(B:B),B:B))", "=SUM(IF(B:B>0,B:B,0))"], False),
    ("filter", "col", CLEAN, ["=FILTER(B:B,A:A=\"East\")", "=ROWS(FILTER(A:A,A:A<>\"\"))",
                              "=ROWS(FILTER(A:A,A:A=\"\"))", "=FILTER(A:B,B:B>5)"], True),
    ("unary-and-ops", "col", CLEAN, ["=SUM(-B:B)", "=SUM(B:B^2)", "=SUM(B:B/2)", "=SUM(B:B%)",
                                     "=SUM(B:B-1)", "=SUM(--(A:A&\"\"=\"\"))"], True),
    ("headers-and-errors", "col", MIXED, ["=SUM(B:B*2)", "=MAX(B:B*1)", "=SUMPRODUCT((A:A=\"East\")*B:B)",
                                          "=SUM(IFERROR(B:B*1,0))", "=SUM(IFERROR(--(A:A=\"\"),0))"], True),
    ("empty-column", "col", FIVE, ["=SUM(C:C*2)", "=SUM(--(C:C*1=0))", "=ROWS(FILTER(C:C,C:C<>\"\"))",
                                   "=SUM(A:A*C:C)", "=SUMPRODUCT(--(C:C=\"\"))"], True),
    # The used range already reaches the sheet's last row or column: clipping changes nothing.
    ("last-row", "col", FIVE + [("A1048576", "7")], ["=SUM(A:A*2)", "=SUM(--(A:A*1=0))", "=MAX(A:A*1)",
                                                      "=INDEX(A:A*2,1048576)"], False),
    ("spill-extends-used-range", "col", [("A1", "1"), ("A2", "=SEQUENCE(4)")],
     ["=SUM(A:A*2)", "=SUM(--(A:A*1=0))", "=SUM(--(A:A=\"\"))", "=ROWS(FILTER(A:A,A:A>0))"], True),
    ("mismatched-operands", "col", FIVE + [("B1", "2"), ("B2", "3")],
     ["=SUM(A:A*B1:B2)", "=SUM(IFERROR(A:A*B1:B10,0))", "=SUM(A1:A3*B:B)"], False),
    ("lookup-over-ops", "col", CLEAN, ["=MATCH(20,B:B*1,0)", "=XLOOKUP(\"West\",A:A&\"\",B:B)",
                                       "=INDEX(B:B*2,3)", "=MATCH(0,B:B*1,0)"], False),
    ("element-wise", "col", CLEAN, ["=SUM(LEN(A:A))", "=SUMPRODUCT(--ISNUMBER(B:B))", "=SUMPRODUCT(--ISTEXT(A:A))",
                                    "=SUM(ABS(B:B))"], False),
    ("element-wise-blank", "col", CLEAN, ["=SUMPRODUCT(--ISBLANK(A:A))", "=SUM(--ISBLANK(B:B))",
                                          "=SUMPRODUCT(--NOT(ISTEXT(A:A)))"], True),
    ("xlookup-concatenated", "col", [("A1", "East"), ("A2", "West"), ("A3", "East"), ("A4", "North"),
                                     ("B1", "1"), ("B2", "1"), ("B3", "2"), ("B4", "1"),
                                     ("C1", "10"), ("C2", "20"), ("C3", "30"), ("C4", "40")],
     ["=XLOOKUP(\"East2\",A:A&B:B,C:C)", "=XLOOKUP(\"North1\",$A:$A&$B:$B,$C:$C)",
      "=XLOOKUP(\"South1\",A:A&B:B,C:C)", "=XLOOKUP(4,B:B*2,C:C)", "=XLOOKUP(\"\",A:A&B:B,C:C)"], True),
    # A scalar leaf whose own formula broadcasts a column of exactly the cut's height (the used
    # rows + 1) by a row: evaluated while the whole-column expression runs, it must still compute
    # (CHIS-89 pin review of a29caef: the cut's 1E6-limit rule leaked into it as #ERROR!).
    ("cut-height-leaf", "col", [*FIVE, *[(f"D{i}", str(i)) for i in range(1, 11)], ("E1", "1"), ("F1", "2"),
                                ("C9", "=SUM(D1:D11*E1:F1)")],
     ["=SUM(A:A*C9)", "=SUMPRODUCT(A:A*C9)", "=MAX(A:A-C9)"], False),
    # A dormant loop through the arm a scalar IF does not take (m9.md §7: only executed reads
    # pin #CIRC!): pristine never reads C1/C2, so H1/K1 compute (CHIS-89 re-pin review of dd2992b,
    # whose pre-evaluation read every arm).
    ("dormant-arm-loop", "col", [*FIVE, ("D1", "TRUE"), ("C1", "=H1+1"), ("C2", "=K1+1"), ("C3", "=N1+1")],
     ["=SUM(IF(D1,A:A*2,C1))", "=SUM(IF(D1,A:A,SUM(C2)))", "=SUMPRODUCT(IF(NOT(D1),C3,A:A))"], False),
    # The same for the other lazy functions: IFERROR/IFNA's fallback is read only for an error or an
    # array value; IFS, SWITCH and CHOOSE read only the arm they pick.
    ("dormant-arms-lazy-functions", "col",
     [*FIVE, ("D1", "TRUE"), ("D2", "7"), ("C1", "=H1+1"), ("C2", "=K1+1"), ("C3", "=N1+1"), ("C4", "=Q1+1"),
      ("C5", "=T1+1")],
     ["=SUM(IFERROR(D2,A:A+C1))", "=SUM(IFNA(D2,A:A*C2))", "=SUM(IFS(D1,A:A*2,TRUE,C3))",
      "=SUM(SWITCH(2,1,C4,2,A:A))", "=SUM(CHOOSE(1,A:A*2,C5))"], False),
    # Several leaves are errors: the error pristine meets first is the answer.
    ("first-error", "col", [*FIVE, ("B1", "=1/0"), ("C1", "=NA()"), ("D1", "TRUE"), ("D2", "=\"x\"+1")],
     ["=SUM(A:A*B1+C1)", "=SUM(A:A*SUM(C1)+SUM(B1))", "=SUM(C1-A:A*B1)", "=SUMPRODUCT(IF(D1,B1,A:A)+C1)",
      "=SUM(A:A+IFERROR(C1,B1))", "=SUM(D2*A:A+B1)", "=MAX(IFNA(B1,A:A)+C1)"], False),
    # INDIRECT and OFFSET leaves, alone and inside single-valued functions.
    ("dynamic-leaves", "col", [*FIVE, ("B1", "3"), ("B2", "4"), ("D3", "2")],
     ["=SUM(A:A*SUM(INDIRECT(\"B1:B2\")))", "=SUM(A:A*INDIRECT(\"B1\"))", "=SUM(A:A*SUM(OFFSET(B1,0,0,2,1)))",
      "=SUMPRODUCT(A:A*INDIRECT(\"B\"&D3))", "=SUM(A:A*SUM(INDIRECT(\"A:A\")))",
      "=SUM(INDIRECT(\"A:A\")*2)"], False),
    # Empty values inside the cut expression (an empty IFERROR/IFNA value, an empty implicit
    # intersection), next to bounded arrays of other heights, and with the first cut column used
    # down to the sheet's last row (the cut is then not taken).
    ("empty-values", "col", [*FIVE, ("B1", "3"), ("B2", "4"), ("B3", "5"), ("D1", "TRUE")],
     ["=SUM(A:A*0+IFERROR(D9,B1:B3))", "=SUM(A:A+IFNA(D9,B1:B2))", "=SUM(A:A*IF(D1,D9,0)+B1:B2)",
      "=SUMPRODUCT(A:A+IFERROR(D9,B1:B3))", "=SUM(A:A+@C:C)", "=COUNT(A:A+IFERROR(D9,B1:B3))",
      "=SUM(A:A*0+IFERROR(D9,{1;2;3}))"], True),
    ("empty-values-last-row", "col", [*FIVE, ("B1", "3"), ("A1048576", "=SUM(B1:B2)")],
     ["=SUM(A:A+IFERROR(D9,0))", "=SUM(A:A*IFERROR(D9,1))", "=SUMPRODUCT(A:A*(1+@C:C))"], False),
    ("row-sum", "row", ROW5, ["=SUM(1:1*2)", "=SUMPRODUCT((1:1>2)*1:1)", "=SUM($1:$1*Sheet1!1:1)"], False),
    ("row-virtual", "row", ROW5, ["=COUNTIF(1:1*1,0)", "=COLUMNS(1:1*1)", "=AVERAGE(1:1*1)",
                                  "=SUM(--(1:1=\"\"))"], True),
    ("row-last-column", "row", ROW5 + [("XFD1", "9")], ["=SUM(1:1*2)", "=SUM(--(1:1*1=0))",
                                                        "=INDEX(1:1*2,16384)"], False),
    ("row-filter", "row", ROW5 + [("A2", "x"), ("C2", "x")], ["=FILTER(1:1,2:2=\"x\")",
                                                             "=COLUMNS(FILTER(1:1,2:2<>\"x\"))"], True),
]

# (weight, values): mostly numbers and keys, as data columns are; errors are rare.
VALUES = [(60, ["1", "2", "3", "-4", "0", "2.5", "0.1", "10", "100", "=ROW()", "'5"]),
          (22, ["x", "East", "West", "abc", "3 apples", "=\"x\""]), (8, ["=\"\""]), (6, ["TRUE", "FALSE"]),
          (4, ["=1/0", "=NA()"])]


def draw_value(rng):
    group = rng.choices([v for _, v in VALUES], weights=[w for w, _ in VALUES])[0]
    return rng.choice(group)
WHOLE_OPS = ["*", "+", "-", "/", "^", "&", "=", "<>", ">", "<", ">=", "<="]

TEMPLATES = [
    "=SUM({X}*{Y})", "=SUM({X}*2)", "=SUM({X}+1)", "=SUM({X}-{Y})", "=SUM({X}/2)", "=SUM(-{X})",
    "=SUM({X}^2)", "=SUM({X}%)", "=SUMPRODUCT(({X}=\"x\")*{Y})", "=SUMPRODUCT({X}*{Y})",
    "=SUMPRODUCT(--({X}>0),{Y})", "=SUMPRODUCT(--({X}<>\"\"))", "=COUNT({X}*1)", "=COUNT({X}>0)",
    "=COUNTA({X}*1)", "=COUNTIF({X}*1,0)", "=COUNTIF({X}*1,\">0\")", "=COUNTIF({X}&\"\",\"\")",
    "=SUM(--({X}=\"\"))", "=SUM(--({X}=0))", "=SUM(--({X}*1=0))", "=SUMPRODUCT(--({X}=\"\"),{Y})", "=SUM(({X}>=2)*({Y}<5))", "=AVERAGE({X}*1)",
    "=AVERAGE(IF({X}>0,{X}))", "=AVERAGE(IF({X}=\"East\",{Y}))", "=MAX({X}*2)", "=MIN({X}*2)", "=MAX(-{X})",
    "=MAX(IF({X}>0,{X}))", "=ROWS({X}*1)", "=COLUMNS({X}*1)", "=ROWS(FILTER({X},{X}<>\"\"))",
    "=COLUMNS(FILTER({X},{X}<>\"\"))", "=ROWS(FILTER({X},{X}=\"\"))", "=FILTER({Y},{X}=\"x\")",
    "=FILTER({X},{X}>0)", "=SUM(IF({X}>0,{X},0))", "=SUM(IF(ISNUMBER({X}),{X}))", "=SUM(IFERROR({X}*1,0))",
    "=SUM(LEN({X}&\"\"))", "=OR({X}>5)", "=AND({X}*0=0)", "=SUM(({X}>0)+({Y}>0))", "=SUMPRODUCT({X}*({Y}+1))",
    "=INDEX({X}*2,3)", "=MATCH(4,{X}*2,0)", "=SUM({X}{OP}{Y})", "=COUNTIF({X}{OP}{Y},TRUE)",
    "=SUM(IFERROR({X}{OP}{Y},0))", "=SUM(N(+{X}))", "=ROWS(UNIQUE({X}*1))",
    # Element-wise functions over a whole line (Noggin ruling 2026-12-13); ISBLANK is blank-sensitive.
    "=SUM(LEN({X}))", "=SUMPRODUCT(--ISNUMBER({X}))", "=SUMPRODUCT(--ISTEXT({X}))", "=SUM(ABS({X}))",
    "=SUMPRODUCT(--ISBLANK({X}))", "=SUM(IFERROR(ABS({X}),0))", "=SUMPRODUCT(LEN({X})*({X}<>\"\"))",
    # XLOOKUP over a computed key column (concatenated keys), returning another whole line.
    "=XLOOKUP(\"x\",{X}&\"\",{W})", "=XLOOKUP(\"East1\",{X}&{W},{W})", "=XLOOKUP(4,{X}*2,{W})",
]


def scalar_or_bounded(rng, kind, other):
    """A Y operand: another whole line, a number, a text, or a bounded slice of a line."""
    pick = rng.random()
    if pick < 0.55:
        return line(kind, other)
    if pick < 0.7:
        return rng.choice(["2", "0", "-1", "0.5", "\"x\"", "TRUE"])
    a = rng.randrange(1, 8)
    b = a + rng.choice([0, 1, 3, 9, 40])
    return f"{at(kind, other, a)}:{at(kind, other, b)}"


def whole(rng, kind):
    """An X operand: a whole column or row, sometimes absolute, sheet-qualified or two wide."""
    i = rng.randrange(1, COL_DATA + 1)
    x = line(kind, i)
    pick = rng.random()
    if pick < 0.1:
        a = x.split(":")[0]
        x = f"${a}:${a}"
    elif pick < 0.2:
        x = f"Sheet1!{x}"
    elif pick < 0.28 and i < COL_DATA:
        x = f"{line(kind, i).split(':')[0]}:{line(kind, i + 1).split(':')[0]}"
    return x, i


def random_book(rng, kind):
    lines = COL_DATA if kind == "col" else ROW_DATA
    limit = SHEET_ROWS if kind == "col" else SHEET_COLS
    data, taken = [], set()
    for i in range(1, lines + 1):
        if rng.random() < 0.12:
            continue  # an empty line: its whole column or row has no used range
        last = rng.choice([1, 2, 3, 5, 8, 13, 21, 40, 40, 120, 600])
        density = rng.choice([0.25, 0.5, 0.8, 1.0])
        for pos in range(1, last + 1):
            if (i, pos) in taken or rng.random() > density:
                continue
            value = draw_value(rng)
            if rng.random() < 0.04 and all((i, pos + k) not in taken for k in range(1, 5)):
                k = rng.randrange(2, 5)
                value = f"=SEQUENCE({k})" if kind == "col" else f"=SEQUENCE(1,{k})"
                taken.update((i, pos + j) for j in range(k))
            taken.add((i, pos))
            data.append((at(kind, i, pos), value))
        if rng.random() < 0.06:
            data.append((at(kind, i, limit), rng.choice(["1", "x", "0"])))  # the sheet's last row/column
    formulas = []
    for _ in range(rng.randrange(3, 7)):
        x, i = whole(rng, kind)
        other = rng.choice([j for j in range(1, lines + 1) if j != i] or [i])
        formula = rng.choice(TEMPLATES)
        formula = formula.replace("{OP}", rng.choice(WHOLE_OPS))
        formula = formula.replace("{X}", x).replace("{Y}", scalar_or_bounded(rng, kind, other))
        formula = formula.replace("{W}", line(kind, other))
        formulas.append(formula)
    return book(kind, data, formulas)


def generated(seed, count):
    rng = random.Random(seed)
    return [(f"gen-{i}", random_book(rng, "col" if rng.random() < 0.7 else "row")) for i in range(count)]


def fixed():
    return [(name, book(kind, data, formulas, "virtual" if virtual else ""))
            for name, kind, data, formulas, virtual in FIXED]


# ------------------------------------------------------------------ cells written by formulas

def in_formula_area(kind, cell):
    row, col = address(cell)
    return col >= FIRST_FORMULA if kind == "col" else row >= FIRST_FORMULA - 1


def written(kind, cells):
    return {k: v for k, v in cells.items() if in_formula_area(kind, k)}


# ------------------------------------------------------------------ the naive-clip control

WHOLE_COL = re.compile(r"(?<![A-Za-z0-9!\$:])(?:(Sheet1!))?(\$?)([A-Z]{1,3}):(\$?)([A-Z]{1,3})(?![A-Za-z0-9(])")
WHOLE_ROW = re.compile(r"(?<![A-Za-z0-9!\$:.])(?:(Sheet1!))?(\$?)([0-9]+):(\$?)([0-9]+)(?![0-9])")


def used_extent(kind, cells):
    """The used range of the data area in pristine (typed cells and their spills)."""
    rows = [address(k)[0] for k in cells if not in_formula_area(kind, k)]
    cols = [address(k)[1] for k in cells if not in_formula_area(kind, k)]
    return max(rows, default=1), max(cols, default=1)


def naive_clip(entry, reference_cells):
    """The book with every whole-column/row reference cut to the data's used range."""
    kind = entry["kind"]
    last_row, last_col = used_extent(kind, reference_cells)

    def col(m):
        sheet, d1, a, d2, b = m.groups()
        return f"{sheet or ''}{d1}{a}1:{d2}{b}{last_row}"

    def row(m):
        sheet, d1, a, d2, b = m.groups()
        return f"{sheet or ''}A{d1}{a}:{col_name(last_col)}{d2}{b}"

    clipped = []
    for anchor, formula in entry["formulas"]:
        clipped.append((anchor, (WHOLE_COL if kind == "col" else WHOLE_ROW).sub(col if kind == "col" else row,
                                                                                 formula)))
    return {**entry, "formulas": clipped}


# ------------------------------------------------------------------ runners

def inputs(entry):
    return [*entry["data"], *entry["formulas"]]


def top_call(formula, name):
    """The top-level arguments of `=NAME(...)` when the whole formula is that one call, else None."""
    head = f"={name}("
    if not (formula.startswith(head) and formula.endswith(")")):
        return None
    args, depth, quoted, current = [], 0, False, ""
    for ch in formula[len(head):-1]:
        if ch == '"':
            quoted = not quoted
        elif not quoted:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return None
            elif ch == "," and depth == 0:
                args.append(current)
                current = ""
                continue
        current += ch
    return [*args, current] if depth == 0 and not quoted else None


def oracle_formula(formula):
    """The oracle copy of a formula where the fork follows Excel and pristine does not.

    * M9 changed COUNT over an array to count its numbers, as Excel does (pinned
      count_and_average.rs, §3.1); pristine counts none. A top-level COUNT(x) becomes
      SUMPRODUCT(--ISNUMBER(x)).
    * M9b: XLOOKUP over a computed lookup array is #N/A in pristine; Excel looks it up (register
      entries xlookup-computed-*). A top-level exact-match XLOOKUP(k,lookup,return) becomes
      INDEX(return,MATCH(k,lookup,0)), which pristine evaluates over arrays. The generator's keys
      hold no wildcard characters, so MATCH's wildcards do not apply.
    """
    count = top_call(formula, "COUNT")
    if count is not None and len(count) == 1:
        return f"=SUMPRODUCT(--ISNUMBER({count[0]}))"
    xlookup = top_call(formula, "XLOOKUP")
    if xlookup is not None and len(xlookup) == 3:
        key, lookup, result = xlookup
        return f"=INDEX({result},MATCH({key},{lookup},0))"
    return formula


def pristine(target, entry):
    argv = [rc.NATIVE_DRIVER] if target == "native" else ["node", ROOT / "tests/m9/pristine.mjs", rc.GLUE]
    cells = [*entry["data"], *[(a, oracle_formula(f)) for a, f in entry["formulas"]]]
    kind, out = rc.isolated(argv, json.dumps({"cut": True, "cells": [list(c) for c in cells]}),
                            timeout=CEILING)
    return (kind, json.loads(out)["cells"]) if kind == "ok" else (kind, out)


def regions(entry, reference_cells):
    """One read per formula: its anchor through its reference spill, plus two cells of margin."""
    kind = entry["kind"]
    out = []
    for anchor, _ in entry["formulas"]:
        r0, c0 = address(anchor)
        if kind == "col":
            spill = [address(k)[0] for k in reference_cells if c0 <= address(k)[1] < c0 + 3]
            out.append(f"{ref(r0, c0)}:{ref(min(SHEET_ROWS, max(spill, default=r0) + 2), c0 + 2)}")
        else:
            spill = [address(k)[1] for k in reference_cells if r0 <= address(k)[0] < r0 + 3]
            out.append(f"{ref(r0, c0)}:{ref(r0 + 2, min(SHEET_COLS, max(spill, default=c0) + 2))}")
    return out


def candidate(target, entry, reference_cells):
    host = rc.Host(target)
    timer = threading.Timer(CEILING, host.proc.kill)
    timer.start()
    try:
        handle = host.call({"op": "create", "clock_ms": "0", "seed": "1"})["ok"]["handle"]
        # The session API takes at most 500 edits a batch: data first, the formulas last.
        batches = [entry["data"][i:i + BATCH] for i in range(0, len(entry["data"]), BATCH)] + [entry["formulas"]]
        for batch in batches:
            edits = [{"ref": r, "input": text} for r, text in batch]
            applied = host.call({"op": "apply", "handle": handle, "clock_ms": "0", "seed": "1", "edits": edits})
            if "ok" not in applied:
                return "refused", applied
        cells = {}
        for area in regions(entry, reference_cells):
            start, _, end = area.partition(":")
            r0, c0 = address(start)
            read = host.call({"op": "read", "handle": handle, "ref": area, "limit": READ, "formulas": False})
            if "ok" not in read:
                return "refused", read
            for r, values in enumerate(read["ok"]["values"], r0):
                for c, v in enumerate(values, c0):
                    if v != BLANK:
                        cells[ref(r, c)] = v
        return "ok", cells
    except EOFError as died:
        if not timer.is_alive():
            return "hang", f"no answer within {CEILING:g} s"
        return "trap", " ".join(str(died).split())[-240:]
    finally:
        timer.cancel()
        if host.proc.poll() is None:
            host.proc.kill()
        host.proc.wait()


def compare(kind, reference, got):
    """Failures of `got` against `reference` over the cells formulas write."""
    rk, rcells = reference
    gk, gcells = got
    if gk != "ok":
        return [f"{gk}: {str(gcells)[:240]}"]
    want, have = written(kind, rcells), written(kind, gcells)
    problems = []
    for cell in sorted(set(want) | set(have), key=address):
        if want.get(cell, BLANK) != have.get(cell, BLANK):
            problems.append(f"{cell} = {have.get(cell, BLANK)}, pristine {want.get(cell, BLANK)}")
    return problems


def describe(entry):
    return "; ".join(f"{a} {f}" for a, f in entry["formulas"])


# ------------------------------------------------------------------ phases

def references(cases, targets):
    jobs = [(name, entry, t) for name, entry in cases for t in targets]
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda j: pristine(j[2], j[1]), jobs))
    return {(name, t): r for (name, _, t), r in zip(jobs, results)}


def oracle_phase(cases, targets):
    t0 = time.monotonic()
    refs = references(cases, targets)
    failures = []
    for (name, t), (kind, cells) in refs.items():
        if kind != "ok":
            failures.append(f"pristine {t} {name}: {kind} {str(cells)[:200]}")
    # The generator must exercise the class: every book's formulas write a value.
    for name, entry in cases:
        r = refs[(name, targets[0])]
        if r[0] == "ok":
            for anchor, formula in entry["formulas"]:
                if anchor not in r[1]:
                    failures.append(f"generator {name}: {anchor} {formula} wrote nothing")
    # Naive-clip control: a bounded path that ignores the virtual blank rows must fail.
    clipped = [(name, naive_clip(entry, refs[(name, "native")][1])) for name, entry in cases
               if refs[(name, "native")][0] == "ok"]
    clip_refs = references(clipped, ["native"])
    caught = {name for name, entry in clipped
              if compare(entry["kind"], refs[(name, "native")], clip_refs[(name, "native")])}
    for name, entry in cases:
        if entry["note"] == "virtual" and name not in caught:
            failures.append(f"naive-clip control: fixed virtual-blank case {name} does not discriminate")
    gen = [name for name, _ in cases if name.startswith("gen-")]
    share = len([n for n in gen if n in caught]) / max(1, len(gen))
    if gen and share < 0.25:
        failures.append(f"naive-clip control: only {share:.0%} of generated books discriminate (need 25%)")
    # Self-check of the grader: pristine graded against itself passes, one changed cell fails.
    for name, entry in cases[:3]:
        r = refs[(name, "native")]
        if compare(entry["kind"], r, r):
            failures.append(f"grader: pristine fails against itself on {name}")
        anchor = entry["formulas"][0][0]
        bent = ("ok", {**r[1], anchor: ["number", "4045000000000000"]})
        if not compare(entry["kind"], r, bent) and r[1].get(anchor) != bent[1][anchor]:
            failures.append(f"grader: a changed {anchor} on {name} is not caught")
    for f in failures:
        print(f"M9b FAIL parity oracle: {f}", flush=True)
    print(f"M9b parity oracle: {len(cases)} books ({sum(len(e['formulas']) for _, e in cases)} formulas) on "
          f"{', '.join(targets)}; naive clip caught {len(caught)} books ({share:.0%} of generated); "
          f"{'FAILED' if failures else 'OK'} in {time.monotonic() - t0:.0f} s", flush=True)
    return refs, failures


def candidate_phase(cases, refs, targets):
    t0 = time.monotonic()
    for path in [rc.M8_NATIVE] * ("native" in targets) + [rc.MODULE] * ("wasm" in targets):
        if not path.is_file():
            raise SystemExit(f"candidate missing: {path.relative_to(ROOT)} (run python3 -B tests/m9/build.py)")
    jobs = [(name, entry, t) for name, entry in cases for t in targets if refs[(name, t)][0] == "ok"]
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda j: candidate(j[2], j[1], refs[(j[0], j[2])][1]), jobs))
    failing = set()
    for (name, entry, t), result in zip(jobs, results):
        problems = compare(entry["kind"], refs[(name, t)], result)
        if problems:
            failing.add(name)
            print(f"M9b FAIL parity {t} {name}: {'; '.join(problems)[:400]} [{describe(entry)[:400]}]", flush=True)
    print(f"M9b parity candidate: {len(failing)}/{len(cases)} books failed ({', '.join(targets)}; "
          f"{time.monotonic() - t0:.0f} s)", flush=True)
    return failing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--seed", type=int, default=int(os.environ.get("M9B_SEED", "0") or 0))
    parser.add_argument("--books", type=int, default=int(os.environ.get("M9B_BOOKS", "60")))
    parser.add_argument("--targets", default="native,wasm")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    targets = args.targets.split(",")
    if not args.no_build:
        rc.build_drivers()
    seed = args.seed or random.SystemRandom().randrange(1, 2**62)
    print(f"==> M9b parity seed {seed}: {len(FIXED)} fixed books + {args.books} generated", flush=True)
    cases = fixed() + generated(seed, args.books)
    refs, failures = oracle_phase(cases, targets)
    if failures:
        return 1
    if args.oracle_only:
        return 0
    return 1 if candidate_phase(cases, refs, targets) else 0


if __name__ == "__main__":
    sys.exit(main())
