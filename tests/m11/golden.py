"""Excel's behaviour, written down case by case (docs/contracts/m11.md §2.1, §3, §9).

Structure cases are abstract operations (tests/m11/mirror.py kinds) with the Excel result of the
cells and names they check. Format cases are (input, format code, Excel display), taken from
Microsoft's documentation ("Number format codes", "Review guidelines for customizing a number
format") and Excel's documented General and rounding behaviour. A case listed in a register entry
(tests/m11/deviations.toml) is one where pristine IronCalc differs from Excel; every other case
must match pristine (the oracle phase checks both)."""

import struct


def N(x):
    return ["number", struct.pack(">d", float(x)).hex()]


REF = ["error", "#REF!"]


def I(sheet, row, col, text):
    return {"kind": "input", "sheet": sheet, "row": row, "col": col, "input": text}


def ROWS(kind, sheet, at, count=1):
    return {"kind": kind, "sheet": sheet, "at": at, "count": count}


def NAME(name, definition, scope=None):
    return {"kind": "defineName", "name": name, "scope": scope, "definition": definition}


S = "Sheet1"
DATA = {"kind": "addSheet", "name": "Data", "index": 1}
BASE = [I(S, 5, 1, "5"), I(S, 1, 2, "=A5"), I(S, 2, 2, "=SUM(A1:A10)"), I(S, 3, 2, "=$A$5"), I(S, 4, 2, "=SUM(A:A)"),
        I(S, 6, 2, "=SUM(5:5)")]

# Each case: setup (one batch), ops (one batch), cells {"Tab!A1": (formula or None, value)}, names {name: definition}
STRUCTURE = [
    {"id": "insert-rows-moves-references", "setup": BASE, "ops": [ROWS("insertRows", S, 5, 2)],
     "cells": {"Sheet1!B1": ("=A7", N(5)), "Sheet1!B3": ("=$A$7", N(5)), "Sheet1!A7": (None, N(5)),
               "Sheet1!B2": ("=SUM(A1:A12)", N(5)), "Sheet1!B4": ("=SUM(A:A)", N(5)), "Sheet1!B8": ("=SUM(7:7)", N(5))}},
    {"id": "insert-rows-at-last-row-grows-range", "setup": BASE, "ops": [ROWS("insertRows", S, 10)],
     "cells": {"Sheet1!B2": ("=SUM(A1:A11)", N(5))}},
    {"id": "insert-rows-past-end-keeps-range", "setup": BASE, "ops": [ROWS("insertRows", S, 11)],
     "cells": {"Sheet1!B2": ("=SUM(A1:A10)", N(5))}},
    {"id": "insert-rows-above-range-moves-it", "setup": BASE, "ops": [ROWS("insertRows", S, 1)],
     "cells": {"Sheet1!B3": ("=SUM(A2:A11)", N(5)), "Sheet1!B2": ("=A6", N(5))}},
    {"id": "delete-row-of-reference", "setup": BASE, "ops": [ROWS("deleteRows", S, 5)],
     "cells": {"Sheet1!B1": ("=#REF!", REF), "Sheet1!B3": ("=#REF!", REF), "Sheet1!B2": ("=SUM(A1:A9)", N(0)),
               "Sheet1!B4": ("=SUM(A:A)", N(0)), "Sheet1!B5": ("=SUM(#REF!)", REF)}},
    {"id": "delete-rows-whole-range", "setup": [I(S, 20, 3, "=SUM(A1:A10)"), I(S, 21, 3, "=SUM(A5:A12)"), I(S, 11, 1, "4")],
     "ops": [ROWS("deleteRows", S, 1, 10)],
     "cells": {"Sheet1!C10": ("=SUM(#REF!)", REF), "Sheet1!C11": ("=SUM(A1:A2)", N(4))}},
    {"id": "delete-rows-range-tail", "setup": [I(S, 20, 3, "=SUM(A1:A10)"), I(S, 3, 1, "2")],
     "ops": [ROWS("deleteRows", S, 8, 5)], "cells": {"Sheet1!C15": ("=SUM(A1:A7)", N(2))}},
    {"id": "delete-rows-range-head", "setup": [I(S, 20, 3, "=SUM(A1:A10)"), I(S, 3, 1, "2")],
     "ops": [ROWS("deleteRows", S, 1)], "cells": {"Sheet1!C19": ("=SUM(A1:A9)", N(2)), "Sheet1!A2": (None, N(2))}},
    {"id": "insert-columns-moves-references", "setup": [I(S, 1, 3, "4"), I(S, 1, 1, "=C1"), I(S, 2, 1, "=SUM(B1:D1)"),
                                                        I(S, 3, 1, "=SUM(C:C)"), I(S, 4, 1, "=SUM(1:1)")],
     "ops": [ROWS("insertColumns", S, 2)],
     "cells": {"Sheet1!A1": ("=D1", N(4)), "Sheet1!A2": ("=SUM(C1:E1)", N(4)), "Sheet1!A3": ("=SUM(D:D)", N(4)),
               "Sheet1!A4": ("=SUM(1:1)", N(8)), "Sheet1!D1": (None, N(4))}},
    {"id": "delete-column-of-reference", "setup": [I(S, 1, 3, "4"), I(S, 1, 1, "=C1"), I(S, 2, 1, "=SUM(B1:D1)"),
                                                   I(S, 3, 1, "=SUM(C:C)")],
     "ops": [ROWS("deleteColumns", S, 3)],
     "cells": {"Sheet1!A1": ("=#REF!", REF), "Sheet1!A2": ("=SUM(B1:C1)", N(0)), "Sheet1!A3": ("=SUM(#REF!)", REF)}},
    {"id": "other-tab-follows-insert", "setup": [DATA, I("Data", 5, 1, "3"), I(S, 1, 1, "=Data!A5"),
                                                 I(S, 2, 1, "=SUM(Data!A1:A9)")],
     "ops": [ROWS("insertRows", "Data", 2, 3)],
     "cells": {"Sheet1!A1": ("=Data!A8", N(3)), "Sheet1!A2": ("=SUM(Data!A1:A12)", N(3)), "Data!A8": (None, N(3))}},
    {"id": "other-tab-deleted-reference", "setup": [DATA, I("Data", 5, 1, "3"), I(S, 1, 1, "=Data!A5"),
                                                    I(S, 2, 1, "=SUM(Data!A5:A6)")],
     "ops": [ROWS("deleteRows", "Data", 5, 2)],
     "cells": {"Sheet1!A1": ("=Data!#REF!", REF), "Sheet1!A2": ("=SUM(Data!#REF!)", REF)}},
    {"id": "name-follows-insert", "setup": [NAME("Rate", "=Sheet1!$B$2"), I(S, 2, 2, "7"), I(S, 1, 4, "=Rate*2"),
                                            NAME("Block", "=Sheet1!$A$1:$A$10"), I(S, 3, 1, "5"), I(S, 2, 4, "=SUM(Block)")],
     "ops": [ROWS("insertRows", S, 1)],
     "cells": {"Sheet1!D2": ("=Rate*2", N(14)), "Sheet1!D3": ("=SUM(Block)", N(5))},
     "names": {"Rate": "Sheet1!$B$3", "Block": "Sheet1!$A$2:$A$11"}},
    {"id": "name-follows-columns", "setup": [NAME("Rate", "=Sheet1!$B$2"), I(S, 2, 2, "7"), I(S, 1, 4, "=Rate*2")],
     "ops": [ROWS("insertColumns", S, 1, 2)],
     "cells": {"Sheet1!F1": ("=Rate*2", N(14))}, "names": {"Rate": "Sheet1!$D$2"}},
    {"id": "name-of-deleted-row", "setup": [NAME("Rate", "=Sheet1!$B$2"), I(S, 2, 2, "7"), I(S, 1, 4, "=Rate*2"),
                                            NAME("Block", "=Sheet1!$A$1:$A$10"), I(S, 3, 1, "5"), I(S, 4, 4, "=SUM(Block)")],
     "ops": [ROWS("deleteRows", S, 2)],
     "cells": {"Sheet1!D1": ("=Rate*2", REF), "Sheet1!D3": ("=SUM(Block)", N(5))},
     "names": {"Rate": "Sheet1!#REF!", "Block": "Sheet1!$A$1:$A$9"}},
    {"id": "rename-tab-rewrites-references", "setup": [DATA, I("Data", 5, 1, "3"), I(S, 1, 1, "=Data!A5*2"),
                                                       NAME("Pick", "=Data!$A$5"), I(S, 2, 1, "=Pick")],
     "ops": [{"kind": "renameSheet", "sheet": "Data", "name": "My Data"}],
     "cells": {"Sheet1!A1": ("='My Data'!A5*2", N(6)), "Sheet1!A2": ("=Pick", N(3))}, "names": {"Pick": "'My Data'!$A$5"}},
    {"id": "delete-tab-references", "setup": [DATA, I("Data", 5, 1, "3"), I(S, 1, 1, "=Data!A5"),
                                              I(S, 2, 1, "=SUM(Data!A1:A9)"), NAME("Pick", "=Data!$A$5"), I(S, 3, 1, "=Pick")],
     "ops": [{"kind": "deleteSheet", "sheet": "Data"}],
     "cells": {"Sheet1!A1": ("=#REF!A5", REF), "Sheet1!A2": ("=SUM(#REF!A1:A9)", REF), "Sheet1!A3": ("=Pick", REF)},
     "names": {"Pick": "#REF!$A$5"}},
    {"id": "delete-tab-not-revived", "setup": [DATA, I("Data", 5, 1, "3"), I(S, 1, 1, "=Data!A5")],
     "ops": [{"kind": "deleteSheet", "sheet": "Data"}, {"kind": "addSheet", "name": "Data", "index": 1},
             I("Data", 5, 1, "9")],
     "cells": {"Sheet1!A1": ("=#REF!A5", REF)}},
    {"id": "delete-tab-local-names", "setup": [DATA, NAME("Here", "=Data!$A$1", "Data"), NAME("There", "=Sheet1!$A$1")],
     "ops": [{"kind": "deleteSheet", "sheet": "Data"}], "names": {"There": "Sheet1!$A$1"}},
    {"id": "move-tab-keeps-references", "setup": [DATA, I("Data", 1, 1, "3"), I(S, 1, 1, "=Data!A1*2")],
     "ops": [{"kind": "moveSheet", "sheet": "Data", "index": 0}], "cells": {"Sheet1!A1": ("=Data!A1*2", N(6))},
     "tabs": ["Data", "Sheet1"]},
    {"id": "spill-respills-after-insert", "setup": [I(S, 1, 1, "=SEQUENCE(4)"), I(S, 1, 3, "=SUM(A1:A4)")],
     "ops": [ROWS("insertRows", S, 3)],
     "cells": {"Sheet1!C1": ("=SUM(A1:A5)", N(10)), "Sheet1!A4": (None, N(4)), "Sheet1!A1": ("=SEQUENCE(4)", N(1))}},
    {"id": "spill-anchor-deleted", "setup": [I(S, 2, 1, "=SEQUENCE(4)"), I(S, 1, 3, "=SUM(A2#)")],
     "ops": [ROWS("deleteRows", S, 2)], "cells": {"Sheet1!C1": ("=SUM(#REF!)", REF)}},
    {"id": "batch-runs-in-order", "setup": [I(S, 1, 1, "old"), I(S, 1, 2, "=A1")],
     "ops": [ROWS("insertRows", S, 1), I(S, 1, 1, "new"), I(S, 1, 3, "=A2")],
     "cells": {"Sheet1!A1": (None, ["text", "new"]), "Sheet1!A2": (None, ["text", "old"]),
               "Sheet1!B2": ("=A2", ["text", "old"]), "Sheet1!C1": ("=A2", ["text", "old"])}},
]

# Refusals: (label, setup, entry, code, reason or None). Candidate only.
REFUSALS = [
    ("data pushed off the sheet", [I(S, 1048576, 1, "x")], {"op": "insertRows", "ref": "1:1"}, "InvalidStructure", "dataOffSheet"),
    ("data pushed off the last column", [I(S, 1, 16384, "x")], {"op": "insertColumns", "ref": "A:A"}, "InvalidStructure", "dataOffSheet"),
    ("deleting the only tab", [], {"op": "deleteSheet", "sheet": "Sheet1"}, "InvalidStructure", "lastSheet"),
    ("rows given a rectangle", [], {"op": "insertRows", "ref": "A1:B2"}, "InvalidStructure", "notWholeRows"),
    ("rows given columns", [], {"op": "deleteRows", "ref": "C:D"}, "InvalidStructure", "notWholeRows"),
    ("columns given rows", [], {"op": "insertColumns", "ref": "3:4"}, "InvalidStructure", "notWholeColumns"),
    ("tab exists (any case)", [], {"op": "addSheet", "name": "SHEET1"}, "InvalidStructure", "sheetExists"),
    ("tab name with a slash", [], {"op": "addSheet", "name": "a/b"}, "InvalidStructure", "invalidSheetName"),
    ("tab name of 32 characters", [], {"op": "addSheet", "name": "x" * 32}, "InvalidStructure", "invalidSheetName"),
    ("empty tab name", [], {"op": "addSheet", "name": ""}, "InvalidStructure", "invalidSheetName"),
    ("tab id taken", [], {"op": "addSheet", "name": "Two", "id": 1}, "InvalidStructure", "sheetIdTaken"),
    ("tab index past the end", [], {"op": "addSheet", "name": "Two", "index": 5}, "InvalidStructure", "invalidIndex"),
    ("rename onto another tab", [{"kind": "addSheet", "name": "Two", "index": 1}],
     {"op": "renameSheet", "sheet": "Sheet1", "name": "two"}, "InvalidStructure", "sheetExists"),
    ("move past the end", [], {"op": "moveSheet", "sheet": "Sheet1", "index": 1}, "InvalidStructure", "invalidIndex"),
    ("unknown tab", [], {"op": "deleteSheet", "sheet": "Nope"}, "MissingSheet", None),
    ("rename an unknown tab", [], {"op": "renameSheet", "sheet": "Nope", "name": "X"}, "MissingSheet", None),
    ("unknown name", [], {"op": "deleteName", "name": "Nope", "scope": None}, "MissingName", None),
    ("name that is a cell", [], {"op": "defineName", "name": "A1", "scope": None, "definition": "=Sheet1!$A$1"},
     "InvalidStructure", "invalidName"),
    ("name with a space", [], {"op": "defineName", "name": "my rate", "scope": None, "definition": "=1"},
     "InvalidStructure", "invalidName"),
    ("name that does not parse", [], {"op": "defineName", "name": "Ok", "scope": None, "definition": "=SUM("},
     "InvalidStructure", "invalidDefinition"),
    ("format over a whole column", [], {"op": "setFormat", "ref": "A:A", "format": "0.00"}, "InvalidStructure", "formatArea"),
    ("format over 10,001 cells", [], {"op": "setFormat", "ref": "A1:A10001", "format": "0.00"}, "FormatAreaExceeded", None),
    ("empty format code", [], {"op": "setFormat", "ref": "A1", "format": ""}, "InvalidRequest", None),
    ("format code over 255 characters", [], {"op": "setFormat", "ref": "A1", "format": "0" * 256}, "InvalidRequest", None),
    ("unknown entry key", [], {"op": "insertRows", "ref": "1:1", "count": 2}, "InvalidRequest", None),
    ("unknown op", [], {"op": "sortRange", "ref": "A1:A2"}, "InvalidRequest", None),
]

# Formats: (input, format code, Excel display).
FORMATS = [
    ("1234.59", "####.#", "1234.6"), ("8.9", "#.000", "8.900"), ("0.631", "0.#", "0.6"), ("12", "#.0#", "12.0"),
    ("1234.568", "#.0#", "1234.57"), ("44.398", "???.???", " 44.398"), ("102.65", "???.???", "102.65 "),
    ("2.8", "???.???", "  2.8  "), ("5.25", "# ???/???", "5   1/4  "), ("5.3", "# ???/???", "5   3/10 "),
    ("12000", "#,###", "12,000"), ("12000", "#,", "12"), ("12200000", "0.0,,", "12.2"), ("12", "00000", "00012"),
    ("123", "00000", "00123"), ("12", '"000"#', "00012"), ("123", '"000"#', "000123"), ("123", '"0"#', "0123"),
    ("8.9", "#.00", "8.90"), ("8.9", "#.##", "8.9"), ("0.08", "0%", "8%"), ("2.8", "0%", "280%"),
    ("125.74", '$0.00" Surplus";$-0.00" Shortage"', "$125.74 Surplus"),
    ("-125.74", '$0.00" Surplus";$-0.00" Shortage"', "$-125.74 Shortage"), ("32", '#\\"', '32"'),
    ("0", "0;-0;;@", ""), ("5", ";;;", ""), ("1234.5", "#,##0.00", "1,234.50"), ("-1234.5", "#,##0.00", "-1,234.50"),
    ("1234.5", "0.00E+00", "1.23E+03"), ("0.000123", "0.00E+00", "1.23E-04"), ("12345", "0.0E+0", "1.2E+4"),
    ("1234.5", '[Blue]#,##0.00_);[Red](#,##0.00);0.00;"sales "@', "1,234.50 "),
    ("-1234.5", '[Blue]#,##0.00_);[Red](#,##0.00);0.00;"sales "@', "(1,234.50)"),
    ("0", '[Blue]#,##0.00_);[Red](#,##0.00);0.00;"sales "@', "0.00"),
    ("abc", '[Blue]#,##0.00_);[Red](#,##0.00);0.00;"sales "@', "sales abc"),
    ("abc", '"gross receipts for "@', "gross receipts for abc"),
    ("50", "[Red][<=100]0;[Blue][>100]0", "50"), ("150", "[Red][<=100]0;[Blue][>100]0", "150"),
    ("45000", "yy", "23"), ("45000", "yyyy", "2023"), ("45000", "m", "3"), ("45000", "mm", "03"),
    ("45000", "mmm", "Mar"), ("45000", "mmmm", "March"), ("45000", "mmmmm", "M"), ("45000", "d", "15"),
    ("45000", "dd", "15"), ("45000", "ddd", "Wed"), ("45000", "dddd", "Wednesday"),
    ("45000", "yyyy-mm-dd", "2023-03-15"), ("45000", "m/d/yyyy", "3/15/2023"), ("45000", "d-mmm-yy", "15-Mar-23"),
    ("45000", "mmm d, yyyy", "Mar 15, 2023"), ("45000.75", "h", "18"), ("45000.75", "hh", "18"),
    ("45000.0625", "h:mm", "1:30"), ("45000.0625", "hh:mm:ss", "01:30:00"), ("0.75", "h AM/PM", "6 PM"),
    ("0.75", "h:mm AM/PM", "6:00 PM"), ("0.25", "h:mm:ss A/P", "6:00:00 A"), ("1.5", "[h]:mm", "36:00"),
    ("0.0104166666666667", "[mm]:ss", "15:00"), ("0.0104166666666667", "[ss]", "900"),
    ("0.5000005787037", "h:mm:ss.00", "12:00:00.05"), ("1.5", "0.0", "1.5"), ("-1.5", "0", "-2"),
    ("2.5", "0", "3"), ("0.125", "0.00", "0.13"), ("1E+15", "#,##0", "1,000,000,000,000,000"),
    ("1.25", "# ?/4", "1 1/4"), ("TRUE", "0.00", "TRUE"), ("abc", "0.00", "abc"), ("=1/0", "0.00", "#DIV/0!"),
    ("1234.5", "General", "1234.5"), ("8%", None, "8%"), ("$1,250.50", None, "$1,250.50"), ("1E+20", None, "1.00E+20"),
    ("1.5E+300", None, "1.50E+300"), ("1", None, "1"), ("-1", None, "-1"), ("0", None, "0"), ("=0.1+0.2", None, "0.3"),
    ("=1/3", None, "0.333333333"), ("=-1/3", None, "-0.333333333"), ("=2/3", None, "0.666666667"),
    ("1234.56789012", None, "1234.56789"), ("-1234.56789012", None, "-1234.56789"), ("12345678901", None, "12345678901"),
    ("-12345678901", None, "-12345678901"), ("123456789012", None, "1.23457E+11"), ("-123456789012", None, "-1.23457E+11"),
    ("=PI()*1E9", None, "3141592654"), ("1234567890.12", None, "1234567890"), ("0.0001234", None, "0.0001234"),
    ("123456.789", None, "123456.789"), ("=2^0.5", None, "1.414213562"), ("100000", None, "100000"),
]
