"""Independent, fixture-specific OOXML reader and recalculation gate (stdlib only)."""

import argparse
import posixpath
import re
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
REVENUE = {
    "revenue-v1.xlsx": (1, 1000, 1259.7120000000002),
    "revenue-v2.xlsx": (3, 2000, 2519.4240000000004),
}
PRECEDENCE = {
    "A1": ('"its "&(2<3)&" blue"', "its TRUE blue"),
    "B1": ('(2<3)&" blue"', "TRUE blue"),
    "C1": ('"its "&(2<3)', "its TRUE"),
    "D1": ('"x"&(1<(2<3))', "xTRUE"),
}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def parse(formula):
    """Excel binary operators, weakest first. Never evaluate Python source."""
    priority = {"<": 1, "&": 2, "+": 3, "*": 4, "^": 5}
    tokens = re.findall(r'"[^"]*"|[A-Za-z][A-Za-z0-9]*|[0-9]+|\S', formula)
    tokens.reverse()

    def expression(minimum):
        require(tokens, f"incomplete formula: {formula!r}")
        left = tokens.pop()
        if left == "(":
            left = expression(1)
            require(tokens and tokens.pop() == ")", f"unmatched '(' in {formula!r}")
        elif left not in ("BaseRevenue", "GrowthRate"):
            require(re.fullmatch(r'"[^"]*"|[0-9]+', left), f"unsupported operand {left!r}")
        while tokens and priority.get(tokens[-1], 0) >= minimum:
            op = tokens.pop()
            left = (op, left, expression(priority[op] + 1))
        return left

    tree = expression(1)
    require(not tokens, f"trailing tokens in {formula!r}")
    return tree


def evaluate(tree, inputs):
    if isinstance(tree, str):
        if tree.startswith('"'):
            return tree[1:-1]
        return float(tree) if tree.isdigit() else inputs[tree]
    op, left, right = tree
    a, b = evaluate(left, inputs), evaluate(right, inputs)
    if op == "&":
        return excel_text(a) + excel_text(b)
    if op == "<":
        if type(a) is not type(b):
            return isinstance(a, float)
        return a.casefold() < b.casefold() if isinstance(a, str) else a < b
    if op == "+":
        return a + b
    if op == "*":
        return a * b
    return a ** b


def excel_text(value):
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return format(value, "g") if isinstance(value, float) else value


def relationships(archive, source):
    directory, filename = posixpath.split(source)
    path = posixpath.join(directory, "_rels", filename + ".rels")
    root = ET.fromstring(archive.read(path))
    result = {}
    for rel in root.findall(PKG + "Relationship"):
        key = rel.attrib["Id"]
        require(key not in result, f"duplicate relationship {key}")
        if rel.get("TargetMode", "Internal") == "Internal":
            target = posixpath.normpath(posixpath.join(directory, rel.attrib["Target"]))
            result[key] = (rel.attrib["Type"], target.lstrip("/"))
    return result


def part(rels, kind, rid=None):
    paths = [path for key, (typ, path) in rels.items()
             if typ == f"{REL}/{kind}" and (rid is None or key == rid)]
    require(len(paths) == 1, f"expected one {kind} relationship for {rid}, got {paths}")
    return paths[0]


def read_book(archive, tabs):
    require(len(set(archive.namelist())) == len(archive.namelist()), "duplicate ZIP member")
    path = part(relationships(archive, ""), "officeDocument")
    workbook = ET.fromstring(archive.read(path))
    rels = relationships(archive, path)
    sheets = workbook.findall(f"{MAIN}sheets/{MAIN}sheet")
    actual = [(s.get("name"), s.get("sheetId"), s.get("state", "visible")) for s in sheets]
    require(actual == [(tab, str(i), "visible") for i, tab in enumerate(tabs, 1)],
            f"sheet order, IDs or visibility changed: {actual}")
    names = {}
    for item in workbook.findall(f"{MAIN}definedNames/{MAIN}definedName"):
        name = item.attrib["name"]
        require(name not in names and "localSheetId" not in item.attrib
                and item.get("hidden", "0") in ("false", "0"), f"not a unique visible workbook name: {name}")
        match = re.fullmatch(r"('[A-Za-z]+'|[A-Za-z]+)!\$([A-Z]+)\$([1-9][0-9]*)", item.text or "")
        require(match, f"{name} is not a fixed cell: {item.text!r}")
        tab, column, row = match.groups()
        names[name] = (tab.strip("'"), column + row)
    cells = {}
    for sheet in sheets:
        path = part(rels, "worksheet", sheet.attrib[f"{{{REL}}}id"])
        root = ET.fromstring(archive.read(path))
        for row in root.findall(f"{MAIN}sheetData/{MAIN}row"):
            for cell in row.findall(MAIN + "c"):
                ref = cell.attrib["r"]
                key = (sheet.attrib["name"], ref)
                require(key not in cells and ref.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ") == row.get("r"),
                        f"duplicate or misplaced cell: {key}")
                if len(cell):
                    cells[key] = cell
    return rels, names, cells


def check_formula(cell, ref, authored, expected, inputs, cache=None):
    formulas = cell.findall(MAIN + "f")
    require(len(formulas) == 1 and formulas[0].text, f"{ref}: missing live formula")
    addr = cell.attrib["r"]
    kind = formulas[0].get("t", "normal")
    require(kind == "normal" or (kind == "array" and formulas[0].get("ref") in (addr, f"{addr}:{addr}")),
            f"{ref}: unexpected formula kind or array bounds")
    formula = formulas[0].text
    tree = parse(formula)
    actual = evaluate(tree, inputs)
    require(type(actual) is type(expected) and actual == expected,
            f"{ref}: recalculation of {formula!r} gave {actual!r}, expected {expected!r}")
    require(tree == parse(authored), f"{ref}: expression changed: {formula!r} vs {authored!r}")
    check_value(cell, ref, expected if cache is None else cache)


def check_value(cell, ref, expected):
    kind = "str" if isinstance(expected, str) else "n"
    values = cell.findall(MAIN + "v")
    require(cell.get("t", "n") == kind and len(values) == 1 and values[0].text,
            f"{ref}: missing or mistyped {kind} value/cache")
    value = values[0].text if kind == "str" else float(values[0].text)
    require(value == expected, f"{ref}: value/cache {value!r}, expected {expected!r}")
    return value


def check_revenue(archive, row, base, expected, cache):
    rels, names, cells = read_book(archive, ["Assumptions", "Summary"])
    require(names == {"GrowthRate": ("Assumptions", f"B{row}"),
                      "BaseRevenue": ("Assumptions", f"B{row + 1}"),
                      "Year3Revenue": ("Summary", "B1")}, f"incorrect name bindings: {names}")
    labels = {("Assumptions", f"A{row}"): "Growth rate",
              ("Assumptions", f"A{row + 1}"): "Base revenue", ("Summary", "A1"): "Year 3 revenue"}
    require(set(cells) == set(names.values()) | set(labels), f"unexpected populated cells: {list(cells)}")
    strings = None
    for ref, label in labels.items():
        cell = cells[ref]
        require(cell.find(MAIN + "f") is None, f"{ref}: label became formula")
        if cell.get("t") == "s":
            if strings is None:
                strings = ET.fromstring(archive.read(part(rels, "sharedStrings"))).findall(MAIN + "si")
            index = int(cell.findtext(MAIN + "v"))
            require(0 <= index < len(strings), f"{ref}: invalid shared string index")
            text = "".join(t.text or "" for t in strings[index].iter(MAIN + "t"))
        elif cell.get("t") == "inlineStr":
            text = "".join(t.text or "" for t in cell.iter(MAIN + "t"))
        else:
            text = check_value(cell, ref, label)
        require(text == label, f"{ref}: label {text!r}, expected {label!r}")
    styles = ET.fromstring(archive.read(part(rels, "styles")))
    xfs = styles.findall(f"{MAIN}cellXfs/{MAIN}xf")
    formats = {"0": "General"}
    for entry in styles.findall(f"{MAIN}numFmts/{MAIN}numFmt"):
        fmt = entry.attrib["numFmtId"]
        require(fmt not in formats, f"duplicate number format {fmt}")
        formats[fmt] = entry.attrib["formatCode"]
    inputs = {}
    for name, ref in names.items():
        cell = cells[ref]
        index = int(cell.get("s", "0"))
        require(0 <= index < len(xfs), f"{name}: invalid style index {index}")
        xf = xfs[index]
        fmt = xf.get("numFmtId", "0")
        if name == "GrowthRate":
            require(formats.get(fmt) == "#,##0%" and xf.get("applyNumberFormat", "1") in ("1", "true"),
                    f"{name}: lost percentage style: {fmt} {formats.get(fmt)}")
        else:
            require(formats.get(fmt) == "General", f"{name}: lost General format")
        if name != "Year3Revenue":
            require(cell.find(MAIN + "f") is None, f"{name}: input became a formula")
            inputs[name] = check_value(cell, name, 0.08 if name == "GrowthRate" else base)
    check_formula(cells[names["Year3Revenue"]], "Year3Revenue",
                  "BaseRevenue*(1+GrowthRate)^3", expected, inputs, cache)


def check(name, source, cache=None):
    with ZipFile(source) as archive:
        if name in REVENUE:
            check_revenue(archive, *REVENUE[name], cache)
        else:
            _, names, cells = read_book(archive, ["Sheet1"])
            require(not names and set(cells) == {("Sheet1", ref) for ref in PRECEDENCE},
                    f"unexpected precedence workbook: {names}, {list(cells)}")
            for ref, (formula, expected) in PRECEDENCE.items():
                check_formula(cells["Sheet1", ref], ref, formula, expected, {})


def rewrite(source, changes):
    """Patch unique fragments of the pinned fixture, not candidate output."""
    result = BytesIO()
    with ZipFile(source) as src, ZipFile(result, "w") as dst:
        for path in src.namelist():
            data = src.read(path)
            for target, before, after in changes:
                if path == target:
                    require(data.count(before.encode()) == 1, f"control fragment not unique: {before}")
                    data = data.replace(before.encode(), after.encode())
            dst.writestr(path, data)
    return result


FIRST = "xl/worksheets/sheet1.xml"
SECOND = "xl/worksheets/sheet2.xml"
BOOK = "xl/workbook.xml"


def positive(fixtures, name):
    if name in REVENUE:
        expected = REVENUE[name][2]
        stale = "1157.6250000000002" if name == "revenue-v1.xlsx" else "2315.2500000000005"
        return rewrite(fixtures / name, [
            (FIRST, ">0.05</v>", ">0.08</v>"),
            (SECOND, f">{stale}</v>", f">{expected}</v>"),
        ])
    extra = ('<c r="B1" t="str"><f>(2&lt;3)&amp;" blue"</f><v>TRUE blue</v></c>'
             '<c r="C1" t="str"><f>"its "&amp;(2&lt;3)</f><v>its TRUE</v></c>'
             '<c r="D1" t="str"><f>"x"&amp;(1&lt;(2&lt;3))</f><v>xTRUE</v></c>')
    return rewrite(fixtures / name, [
        (FIRST, 'ref="A1:A1"', 'ref="A1:D1"'),
        (FIRST, "</row>", extra + "</row>"),
    ])


def controls(fixtures):
    v1, v2, prec = "revenue-v1.xlsx", "revenue-v2.xlsx", "precedence.xlsx"
    good = {name: positive(fixtures, name) for name in (v1, v2, prec)}
    for name, source in good.items():
        check(name, source)
    require(evaluate(parse('"its "&2<3&" blue"'), {}) is False, "broken precedence referee")
    mutants = [
        (v1, BOOK, 'sheetId="2"', 'sheetId="3"', "sheet order"),
        (v1, BOOK, 'name="Summary"', 'name="Other"', "sheet order"),
        (v1, BOOK, 'r:id="rId2"', 'r:id="rId1"', "populated cells"),
        (v1, BOOK, 'name="GrowthRate"', 'name="Missing"', "name bindings"),
        (v2, BOOK, "Assumptions!$B$3", "Assumptions!$B$1", "name bindings"),
        (v1, BOOK, "Summary!$B$1", "Summary!B1", "fixed cell"),
        (v1, BOOK, 'name="GrowthRate"', 'name="GrowthRate" hidden="1"', "visible workbook name"),
        (v1, BOOK, 'name="GrowthRate"', 'name="GrowthRate" localSheetId="0"', "visible workbook name"),
        (v2, FIRST, "<sheetData>", '<sheetData><row r="1"><c r="B1"><v>0.08</v></c></row>', "populated cells"),
        (v2, FIRST, ">0.08</v>", ">0.05</v>", "GrowthRate: value/cache"),
        (v1, FIRST, ">1000</v>", ">2000</v>", "BaseRevenue: value/cache"),
        (v1, FIRST, 's="1"', 's="0"', "percentage style"),
        (v1, "xl/styles.xml", "#,##0%", r"#,##0\%", "percentage style"),
        (v1, SECOND, 'r="B1" cm="1"', 'r="B1" s="1" cm="1"', "lost General format"),
        (v1, "xl/sharedStrings.xml", "Base revenue", "Wrong", "label"),
        (v1, SECOND, "1259.7120000000002", "1157.6250000000002", "Year3Revenue: value/cache"),
        (v2, SECOND, "2519.4240000000004", "2519.424", "Year3Revenue: value/cache"),
        (v1, SECOND, "GrowthRate)^3", "0+GrowthRate)^3", "expression changed"),
        (v2, SECOND, "GrowthRate)^3", "GrowthRate)^2", "recalculation"),
        (v2, SECOND, 'ref="B1:B1"', 'ref="B1:B2"', "array bounds"),
        (v2, SECOND, '<f t="array" ref="B1:B1">BaseRevenue*(1+GrowthRate)^3</f>', "", "missing live formula"),
        (prec, FIRST, "<v>its TRUE blue</v>", "<v>its FALSE blue</v>", "A1: value/cache"),
        (prec, FIRST, "<v>TRUE blue</v>", "", "B1: missing or mistyped"),
        (prec, FIRST, 'r="C1" t="str"', 'r="C1" t="b"', "C1: missing or mistyped"),
        (prec, FIRST, '<f>"its "&amp;(2&lt;3)</f>', "", "C1: missing live formula"),
        (prec, FIRST, "2&lt;3)&amp;&quot;", "1&lt;3)&amp;&quot;", "A1: expression changed"),
        (prec, FIRST, "&amp;(2&lt;3)&amp;", "&amp;2&lt;3&amp;", "A1: recalculation"),
        (prec, FIRST, "<f>(2&lt;3)&amp;", "<f>2&lt;3&amp;", "B1: recalculation"),
        (prec, FIRST, "&amp;(2&lt;3)</f>", "&amp;2&lt;3</f>", "C1: recalculation"),
        (prec, FIRST, "1&lt;(2&lt;3)", "1&lt;2&lt;3", "D1: recalculation"),
    ]
    for name, path, before, after, reason in mutants:
        bad = rewrite(good[name], [(path, before, after)])
        try:
            check(name, bad)
        except AssertionError as error:
            require(reason in str(error), f"{name}: expected {reason!r}, got {error}")
        else:
            raise AssertionError(f"surviving mutant: {name} {before!r} -> {after!r}")
    print(f"M8 independent XLSX controls: {len(good)} positives, {len(mutants)} mutants rejected")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--controls", action="store_true")
    mode.add_argument("directory", nargs="?", type=Path)
    args = parser.parse_args()
    if args.controls:
        controls(Path(__file__).with_name("fixtures"))
    else:
        for name in (*REVENUE, "precedence.xlsx"):
            path = args.directory / name
            try:
                check(name, path)
            except (AssertionError, BadZipFile, ET.ParseError, KeyError, ValueError, OSError) as error:
                raise SystemExit(f"{path}: {error}") from error
        print(f"M8 independent XLSX checks: {args.directory} (3 exports recalculated)")


if __name__ == "__main__":
    main()
