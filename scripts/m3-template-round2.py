"""Oracle-first authored formula template probes. Run with python3 -B."""

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests/m3"))
from gate import build, check, run, wire
from integrity import OVERRIDE, _entries, _flag, _step


@dataclass(frozen=True)
class Pair:
    name: str
    left: str
    right: str
    same: bool
    grammar: str = "parsed"
    across: bool = False


# Coordinates are H4:H6 (or H4:J4 across). Labels describe authored
# structure, not evaluation: e.g. +x, x, and @x can have the same value.
PAIRS = (
    Pair("spacing-and-grouping", "= (A4 + B4)*3", "=((a6)+(b6)) * (3)", True),
    Pair("grouping-changes-precedence", "=(A4+B4)*3", "=A6+(B6*3)", False),
    Pair("grouping-changes-association", "=(A4+B4)+1", "=A6+(B6+1)", False),
    Pair("operand-order", "=A4+B4", "=B6+A6", False),
    Pair("function-name-case", "=ABS(A4)", "=aBs( ((a6)) )", True),
    Pair("call-arity", "=SUM(A4,0)", "=SUM(A6)", False),
    Pair("call-name", "=MIN(A4,0)", "=MAX(A6,0)", False),
    Pair("defined-name-case", "=deskRate+1", "=DESKRATE+1", True),
    Pair("name-not-expansion", "=DeskRate", "=Data!$A$1", False),
    Pair("lambda-parameter-case", "=LAMBDA(delta,delta+1)(A4)", "=lambda(DELTA,DELTA+1)(a6)", True),
    Pair("lambda-body-operation", "=LAMBDA(delta,delta+1)(A4)", "=LAMBDA(delta,delta*1)(A6)", False),
    Pair("numeric-spelling", "=1.0+2", "=1E0+2.00", True),
    Pair("constant-type", '=1&"2"', '="1"&"2"', False),
    Pair("both-axes-down", "=A4+$B4+C$4+$D$4", "=A6+$B6+C$4+$D$4", True),
    Pair("both-axes-across", "=A4+$B4+C$4+$D$4", "=C4+$B4+E$4+$D$4", True, across=True),
    Pair("relative-row-offset", "=A4", "=A4", False),
    Pair("relative-column-offset", "=A4", "=A4", False, across=True),
    Pair("different-absolute-row", "=A$4", "=A$6", False),
    Pair("different-absolute-column", "=$A4", "=$C4", False, across=True),
    Pair("anchor-row-bit", "=A$4", "=A6", False),
    Pair("anchor-column-bit", "=$A4", "=A6", False),
    Pair("range-endpoints", "=SUM($A4:B$4)", "=sum(($A6) : B$4)", True),
    Pair("range-direction", "=SUM(A4:B4)", "=SUM(B6:A6)", False),
    Pair("sheet-quote", "=Data!A4", "='Data'!A6", True),
    Pair("sheet-case", "=Data!A4", "=dAtA!A6", True),
    Pair("quoted-sheet-case", "='Rate Table'!A4", "='rate table'!A6", True),
    Pair("sheet-escaped-quote", "='Bob''s Budget'!A4", "= ('Bob''s Budget'!a6)", True),
    Pair("sheet-escaped-quote-significant", "='Bob''s Budget'!A4", "='Bobs Budget'!A6", False),
    Pair("qualifier-required", "=Sheet1!A4", "=A6", False),
    Pair("different-sheet", "='Rate Table'!A4", "='Data'!A6", False),
    Pair("string-operator-spacing", '="A4 + $B$1 @()%" & A4', '=( "A4 + $B$1 @()%" )&a6', True),
    Pair("string-space", '="A4 + $B$1"', '="A4+ $B$1"', False),
    Pair("string-case", '="A4"', '="a4"', False),
    Pair("string-not-relative", '="A4"&A4', '="A6"&A6', False),
    Pair("string-operator", '="a + b"', '="a - b"', False),
    Pair("string-doubled-quote", '="a"" + b"', '= ( "a"" + b" )', True),
    Pair("string-quote-content", '="a"" + b"', '="a + b"', False),
    Pair("unary-chain-grouping", "=-+-A4", "=-(+(-(A6)))", True),
    Pair("unary-chain-order", "=-+-A4", "=+--A6", False),
    Pair("unary-chain-length", "=--A4", "=A6", False),
    Pair("unary-plus-presence", "=+A4", "=A6", False),
    Pair("unary-scope", "=+(A4+B4)", "=+A6+B6", False),
    Pair("unary-after-binary", "=A4 + + -B4", "=A6+(+(-B6))", True),
    Pair("percent-grouping", "=(A4+B4)%%", "=(((A6)+(B6))%)%", True),
    Pair("percent-count", "=A4%%", "=A6%", False),
    Pair("percent-scope", "=(A4+B4)%", "=A6+B6%", False),
    Pair("percent-vs-arithmetic", "=A4%", "=A6/100", False),
    Pair("at-grouping", "=@(A4+B4)", "=@((a6)+b6)", True),
    Pair("at-scope", "=@(A4+B4)", "=@A6+B6", False),
    Pair("at-required", "=@A4", "=A6", False),
    Pair("at-percent-unary", "=+(@A4%)", "= +((@a6)%)", True),
    # A dangling operator / unmatched delimiter forces parser fallback.
    # Grouping now survives even if it would be redundant in a valid AST.
    Pair("fallback-normalization", "=sum( $A4, 'Data'!B$2)+", "=SUM($a6,DATA!b$2) +", True, "tokens"),
    Pair("fallback-operator", "=A4+", "=A6-", False, "tokens"),
    Pair("fallback-absolute-bit", "=A4+", "=$A6+", False, "tokens"),
    Pair("fallback-absolute-index", "=A$4+", "=A$6+", False, "tokens"),
    Pair("fallback-range", "=SUM($A4:B4)+", "=sum($A6:B6) +", True, "tokens"),
    Pair("fallback-range-order", "=SUM(A4:B4)+", "=SUM(B6:A6)+", False, "tokens"),
    Pair("fallback-grouping", "=(A4)+", "=A6+", False, "tokens"),
    Pair("fallback-early-close-equal-tail", "=) abs(A4)", "=) ABS( a6 )", True, "tokens"),
    Pair("fallback-early-close-distinct-tail", "=)abs(A4)", "=)ABS(b6)", False, "tokens"),
    Pair("fallback-string-spelling", '=" A4 + " &', '= " A4 + "  &', True, "tokens"),
    Pair("fallback-string-content", '=" A4 + " &', '=" A4+ " &', False, "tokens"),
    Pair("fallback-sign-order", "=-+A4+", "=+-A6+", False, "tokens"),
    Pair("fallback-at-percent", "=@A4%+", "=@a6% +", True, "tokens"),
    Pair("fallback-at-percent-order", "=@A4%+", "=A6%@+", False, "tokens"),
    # '~' cannot start an IronCalc token. Only the suffix from that point
    # is opaque; previous tokens still have copy-relative/case identity.
    Pair("opaque-identical", "=~x  +A4", "=~x  +A4", True, "opaque"),
    Pair("opaque-distinct-first-char", "=~x", "=`x", False, "opaque"),
    Pair("opaque-distinct-tail", "=~x  +A4", "=~x  +A6", False, "opaque"),
    Pair("opaque-tail-space", "=A4+~x  y", "=A6+~x y", False, "opaque"),
    Pair("opaque-tail-case", "=A4+~Data", "=A6+~DATA", False, "opaque"),
    Pair("opaque-normalized-prefix", "=abs(A4)+~x  y", "=ABS( a6 )+~x  y", True, "opaque"),
    Pair("opaque-distinct-prefix", "=A4+~x", "=B6+~x", False, "opaque"),
)


# Value checks demonstrate why the oracle is not a template comparator:
# unequal ASTs can return equal results, and a sheet-name case change
# affects upstream resolution even though template identity ignores it.
ZERO = ["number", "0000000000000000"]
ONE = ["number", "3ff0000000000000"]
VALUE_CONTROLS = {
    "constant-type": (["text", "12"], ["text", "12"]),
    "unary-plus-presence": (ZERO, ZERO),
    "sheet-case": (ZERO, ["error", "#REF!"]),
    "lambda-parameter-case": (ONE, ONE),
    "string-doubled-quote": (["text", 'a" + b'], ["text", 'a" + b']),
}


def scenario(pair):
    left = (1, 4, 8)
    middle, right = ((1, 4, 9), (1, 4, 10)) if pair.across else ((1, 5, 8), (1, 6, 8))
    cells = [(*left, pair.left), (*middle, "hole"), (*right, pair.right)]
    book = {"sheets": [[1, "Sheet1"], [23, "Data"], [7, "Rate Table"],
                       [29, "Bob's Budget"], [31, "Bobs Budget"]],
            "names": [["DeskRate", "Data!$A$1"]], "steps": [_step(cells)]}
    return book, left, middle, right


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("debug", "release"), required=True)
    profile = parser.parse_args().profile
    check(len({p.name for p in PAIRS}) == len(PAIRS), "duplicate template probe")
    oracle = build(profile, "oracle")
    jobs = []
    for p in PAIRS:
        book, left, middle, right = scenario(p)
        snap, = run(oracle, book)
        entries = _entries(snap)
        if p.name in VALUE_CONTROLS:
            values = entries[left][1], entries[right][1]
            check(values == VALUE_CONTROLS[p.name], f"{p.name}: unexpected oracle values {values}")
        for addr, formula in ((left, p.left), (right, p.right)):
            raw, value, is_formula = entries[addr]
            check(raw == formula and is_formula, f"{p.name}: oracle lost authored formula {addr}")
            if p.grammar != "parsed":
                check(value[0] == "error", f"{p.name}: malformed formula {addr} returned {value}")
        errors = {tuple(a) for a in snap["parse_errors"]}
        check(errors == ({left, right} if p.grammar != "parsed" else set()),
              f"{p.name}: unexpected oracle parse errors: {errors}")
        check(entries[middle] == ["hole", ["text", "hole"], False], f"{p.name}: not a literal")
        jobs.append((p, book, [_flag(OVERRIDE, middle)] if p.same else []))

    counts = Counter(p.grammar for p in PAIRS)
    print(f"{profile}: oracle verified {len(jobs)} pairs {dict(counts)}; "
          f"equal={sum(p.same for p in PAIRS)} unequal={sum(not p.same for p in PAIRS)}", flush=True)
    candidate = build(profile, "candidate")
    failures = []
    for p, book, want in jobs:
        row, = run(candidate, book)
        if row["flags"] != wire(want):
            failures.append(f"{p.name} [{p.left!r}, {p.right!r}]: expected {wire(want)}, got {row['flags']}")
    print(f"{profile}: {len(jobs) - len(failures)} passed, {len(failures)} failed", flush=True)
    check(not failures, "\n" + "\n".join(failures))


if __name__ == "__main__":
    main()
