"""Run the golden cases (tests/m11/golden.py) against pristine IronCalc or the hosted candidate."""

from golden import FORMATS, STRUCTURE
from harness import Pristine, quote
from mirror import Mirror


def split(ref):
    tab, cell = ref.rsplit("!", 1)
    col = "".join(ch for ch in cell if ch.isalpha())
    row = int(cell[len(col):])
    number = 0
    for ch in col:
        number = number * 26 + ord(ch) - 64
    return tab, row, number


def problems(case, cell, names, tabs):
    """Differences from Excel; `cell(tab, row, col)` gives (formula, value); `names()` {name: definition}."""
    out = []
    for ref, (formula, value) in case.get("cells", {}).items():
        got = cell(*split(ref))
        if got != (formula, value):
            out.append(f"{ref}: {got}, Excel {(formula, value)}")
    if "names" in case:
        got = names()
        want = case["names"]
        if got != want:
            out.append(f"names {got}, Excel {want}")
    if "tabs" in case and tabs() != case["tabs"]:
        out.append(f"tabs {tabs()}, Excel {case['tabs']}")
    return out


def pristine_structure(case):
    """Excel differences of pristine IronCalc on one case, with no register cut."""
    mirror = Mirror(cut=False)
    try:
        for op in case["setup"] + case["ops"]:
            error = mirror.apply(op)
            if error:
                return [f"pristine refused {op}: {error}"]
        mirror.evaluate()
        dump = mirror.main.ok(op="dump")
        ids = {name.upper(): sid for sid, name in dump["sheets"]}
        cells = {(c[0], c[1], c[2]): (c[3], c[4]) for c in dump["cells"]}
        return problems(case,
                        lambda tab, row, col: cells.get((ids[tab.upper()], row, col), (None, ["blank"])),
                        lambda: {n["name"]: n["definition"].lstrip("=") for n in dump["names"]},
                        lambda: [name for _, name in dump["sheets"]])
    finally:
        mirror.close()


def pristine_formats():
    """{index: pristine display} for every format case."""
    oracle = Pristine()
    try:
        for i, (text, code, _) in enumerate(FORMATS, 1):
            oracle.ok(op="input", sheet=1, row=i, col=1, input=text)
            if code is not None:
                oracle.ok(op="setFormat", sheet=1, row=i, col=1, format=code)
        oracle.ok(op="evaluate")
        rows = {c[1]: c[5] for c in oracle.ok(op="dump")["cells"]}
        return {i: rows.get(i, "") for i in range(1, len(FORMATS) + 1)}
    finally:
        oracle.close()


def structure_ids():
    return [case["id"] for case in STRUCTURE]


def format_id(i):
    text, code, _ = FORMATS[i - 1]
    return f"format-{i}"
