"""M11 formats step (docs/contracts/m11.md §3): Excel's golden format table, General's rule over
seeded values, a seeded corpus of common format codes against pristine IronCalc (outside the
register's classes), setFormat, and the read flags."""

import random
import re
import sys
import tempfile
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from golden import FORMATS
from harness import SEED, Failures, Pristine, build, col_name, ctx, f64, session
from mirror import general_ok
from structure import Book

CORPUS_FORMATS = ["0", "0.00", "#,##0", "#,##0.00", "0%", "0.00%", "0.00E+00", "##0.0E+0", "$#,##0.00",
                  "$#,##0.00_);($#,##0.00)", "#,##0.00;[Red]-#,##0.00", "0.000", "#.##", "00000",
                  "yyyy-mm-dd", "m/d/yyyy", "d-mmm-yy", "mmmm d, yyyy", "dddd", "h:mm", "h:mm:ss", "h:mm AM/PM",
                  "[h]:mm:ss", "mm:ss", "yyyy-mm-dd hh:mm", '0.0" kg"', '"Total: "#,##0', "0.0;(0.0);\"zero\""]


def general_problem(x, shown):
    """Why `shown` is not Excel's General display of x (§3), or None."""
    if not general_ok(shown):
        return "longer than 11 characters, not counting a leading minus"
    if x == 0:
        return None if shown == "0" else "zero is 0"
    try:
        value = float(shown)
    except ValueError:
        return "does not read back as a number"
    magnitude = abs(x)
    if 1e-4 <= magnitude < 1e10:
        if "E" in shown:
            return "scientific notation for a number General shows in full"
        places = len(shown.split(".")[1]) if "." in shown else 0
        exact = Decimal(x)
        if Decimal(shown) != exact.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP):
            return f"not the value rounded to {places} places"
        more = exact.quantize(Decimal(1).scaleb(-places - 1), rounding=ROUND_HALF_UP)
        text = format(more, "f").rstrip("0").rstrip(".") if "." in format(more, "f") else format(more, "f")
        if text != shown and general_ok(text):
            return f"shows fewer digits than fit ({text})"
        return None
    if magnitude >= 1e11 or magnitude < 1e-9:
        if not re.fullmatch(r"-?[1-9](\.[0-9]*[1-9])?E[+-][0-9]{2,3}", shown):
            return "not Excel's scientific form"
        if abs(value - x) > abs(x) * 5e-6:
            return "scientific mantissa is not the value to 6 digits"
    return None


def main():
    failures = Failures()
    build()
    rng = random.Random(SEED)
    with tempfile.TemporaryDirectory() as tmp:
        bridge, server = session(Path(tmp))
        oracle = Pristine()
        try:
            # 1. Excel's golden table.
            book = Book(bridge)
            edits = []
            for i, (text, code, _) in enumerate(FORMATS, 1):
                edits.append({"ref": f"A{i}", "input": text})
                if code is not None:
                    edits.append({"op": "setFormat", "ref": f"A{i}", "format": code})
            applied = book.apply(edits)
            failures.check("golden table applies", applied.ok, applied.describe())
            read = book.call("read", {"ref": f"A1:A{len(FORMATS)}", "display": True, "formats": True})
            if failures.check("read display and formats", read.ok and "display" in read.value, read.describe()):
                for i, (text, code, excel) in enumerate(FORMATS, 1):
                    failures.expect(f"Excel display of {text!r} as {code!r} (format-{i})", read.value["display"][i - 1][0], excel)
                    if code is not None:
                        failures.expect(f"format code of row {i}", read.value["formats"][i - 1][0],
                                        "General" if code.lower() == "general" else code)

            # 2. General's rule over seeded values.
            values = [rng.choice([1, -1]) * rng.random() * 10 ** rng.randint(-12, 14) for _ in range(300)]
            values += [rng.randint(-10 ** 12, 10 ** 12) for _ in range(60)] + [round(rng.uniform(-1e4, 1e4), 2) for _ in range(60)]
            book = Book(bridge)
            for start in range(0, len(values), 400):
                book.apply([{"ref": f"B{start + j + 1}", "input": f"={v!r}" if isinstance(v, float) else str(v)}
                            for j, v in enumerate(values[start:start + 400])])
            read = book.call("read", {"ref": f"B1:B{len(values)}", "display": True})
            if failures.check("General values read", read.ok and "display" in read.value, read.describe()):
                bad = 0
                for v, row in zip(values, read.value["display"]):
                    problem = general_problem(float(v), row[0])
                    if problem and bad < 12:
                        failures.append(f"General display of {v!r} is {row[0]!r}: {problem}")
                    bad += bool(problem)

            # 3. Seeded corpus against pristine (codes and values outside the register's classes).
            pairs = []
            for _ in range(240):
                code = rng.choice(CORPUS_FORMATS)
                if any(t in code for t in ("y", "d", "h", "m", "s")):
                    value = rng.randint(1, 60000) + rng.randint(0, 86399) / 86400 + 1e-7
                else:
                    value = round(rng.uniform(-1e6, 1e6) * 10 ** rng.randint(-6, 0), 6) + 3e-9
                pairs.append((code, value))
            book = Book(bridge)
            edits = []
            for j, (code, value) in enumerate(pairs, 1):
                edits += [{"ref": f"C{j}", "input": f"={value!r}"}, {"op": "setFormat", "ref": f"C{j}", "format": code}]
                oracle.ok(op="input", sheet=1, row=j, col=3, input=f"={value!r}")
                oracle.ok(op="setFormat", sheet=1, row=j, col=3, format=code)
            book.apply(edits)
            oracle.ok(op="evaluate")
            want = {c[1]: c[5] for c in oracle.ok(op="dump")["cells"] if c[2] == 3}
            read = book.call("read", {"ref": f"C1:C{len(pairs)}", "display": True})
            if failures.check("corpus read", read.ok and "display" in read.value, read.describe()):
                bad = 0
                for j, (code, value) in enumerate(pairs, 1):
                    got = read.value["display"][j - 1][0]
                    if got != want[j]:
                        if bad < 12:
                            failures.append(f"corpus {value!r} as {code!r}: {got!r}, pristine {want[j]!r}")
                        bad += 1

            # 4. setFormat over a rectangle, General restores, values and formulas untouched.
            book = Book(bridge)
            book.apply([{"ref": "A1", "input": "1.5"}, {"ref": "B2", "input": "=A1*2"}])
            plain = book.call("read", {"ref": "A1:C3", "formulas": True})
            book.apply([{"op": "setFormat", "ref": "A1:C3", "format": "0.000"}])
            formatted = book.call("read", {"ref": "A1:C3", "formulas": True, "display": True, "formats": True})
            failures.expect("setFormat keeps values", formatted.value and formatted.value["values"], plain.value["values"])
            failures.expect("setFormat keeps formulas", formatted.value and formatted.value["formulas"], plain.value["formulas"])
            failures.expect("setFormat sets every cell's code", formatted.value and formatted.value["formats"], [["0.000"] * 3] * 3)
            failures.expect("setFormat display", formatted.value and formatted.value["display"],
                            [["1.500", "", ""], ["", "3.000", ""], ["", "", ""]])
            book.apply([{"op": "setFormat", "ref": "A1:B2", "format": "GENERAL"}])
            again = book.call("read", {"ref": "A1:B2", "display": True, "formats": True})
            failures.expect("General (any case) restores the default", again.value and again.value["formats"], [["General"] * 2] * 2)
            failures.expect("default display", again.value and again.value["display"], [["1.5", ""], ["", "3"]])

            # 5. Read flags: absent by default (M10 shape), each adds its matrix; spills at anchors.
            book = Book(bridge)
            book.apply([{"ref": "A1", "input": "=SEQUENCE(3,2)"}, {"ref": "D1", "input": "=SEQUENCE(1)"},
                        {"ref": "E1", "input": "=SEQUENCE(2)"}, {"ref": "E2", "input": "x"}])
            plain = book.call("read", {"ref": "A1:E3"})
            failures.expect("read without flags has M10's keys", sorted(plain.value or {}), ["cols", "rows", "tx", "values"])
            for flag in ("display", "formats", "spills"):
                one = book.call("read", {"ref": "A1:E3", flag: True})
                failures.expect(f"read {flag} adds only its matrix", sorted(one.value or {}),
                                sorted(["cols", "rows", "tx", "values", flag]))
            spills = book.call("read", {"ref": "A1:E3", "spills": True})
            want_spills = [[{"rows": 3, "cols": 2}, None, None, None, None], [None] * 5, [None] * 5]
            failures.expect("spills: only an anchor whose result spilled", spills.value and spills.value["spills"], want_spills)
            bridge.observer.merge_into(failures)
        finally:
            oracle.close()
            server.stop()
    return failures.report("formats")


if __name__ == "__main__":
    sys.exit(main())
