"""M9 §6.5 text cap (CHIS-88 verify round 2, Noggin ruling 4): every text producer caps its result
at 32,767 characters and answers #VALUE!, as Excel's CONCAT and TEXTJOIN help documents.

    python3 -B tests/m9/build.py                    # once: m8-native and tier3_xlsx.wasm
    python3 -B tests/m9/text_cap.py --oracle-only   # the generator's own controls
    python3 -B tests/m9/text_cap.py                 # every case on native and Node

The cap applies where the text is produced, so an enclosing function sees #VALUE! (LEN of a
34,893-character CONCAT is #VALUE!, as in Excel and as `&` already does). A result of exactly
32,767 characters computes. Characters are counted as Excel counts them (UTF-16 code units); the
generator uses BMP characters of 1, 2 and 3 UTF-8 bytes, so a cap counted in bytes fails.

Every function in crates/engine-base/src/functions/text/ is classified below as a producer (with
a generator template) or as bounded by its arguments (with the reason); a new text function fails
the controls until it is classified. Producers outside that module are listed in PRODUCERS too.
Pristine's longer values are register entries (tests/m9/excel_deviations.toml, class
excel-function); this step grades the boundary on both targets with seeded lengths.
"""

import argparse
import os
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import register_check as rc
from verify_round1 import grade, num

CAP = 32_767
VALUE = ["error", "#VALUE!"]
ERROR = ["error", "#ERROR!"]
TEXT_MODULE = rc.ROOT / "crates/engine-base/src/functions/text"
CHARS = ("x", "y", "ß", "€", "ガ")


def rept(ch, n):
    return f'REPT("{ch}",{n})'


def joined(n, sep):
    return sep.join(str(i) for i in range(1, n + 1))


def split(rng, total):
    """Two lengths, each 1..32,767, summing to total (or to 2 x 32,767 when total is larger)."""
    if total >= 2 * CAP:
        return CAP, CAP
    a = rng.randint(max(1, total - CAP), max(1, min(total - 1, CAP)))
    return a, max(1, total - a)


# name -> template(rng, total) -> (formula producing text, the exact text in Python)
def t_amp(rng, total):
    a, b = split(rng, total)
    c, d = rng.choice(CHARS), rng.choice(CHARS)
    return f"{rept(c, a)}&{rept(d, b)}", c * a + d * b


def t_concat(rng, total, name="CONCAT"):
    a, b = split(rng, total)
    c, d = rng.choice(CHARS), rng.choice(CHARS)
    return f"{name}({rept(c, a)},{rept(d, b)})", c * a + d * b


def t_concatenate(rng, total):
    return t_concat(rng, total, "CONCATENATE")


def t_textjoin(rng, total):
    kind = rng.randrange(3)
    if kind == 0:
        a, b = split(rng, max(2, total - 1))
        c, d = rng.choice(CHARS), rng.choice(CHARS)
        return f'TEXTJOIN(",",TRUE,{rept(c, a)},{rept(d, b)})', c * a + "," + d * b
    if kind == 1:
        k = max(1, min(CAP, (total - 3) // 2))
        c = rng.choice(CHARS)
        return f'TEXTJOIN({rept(c, k)},TRUE,"p","q","r")', "p" + c * k + "q" + c * k + "r"
    n = 1
    while len(joined(n, ",")) < total and n < 200_000:
        n += max(1, (total - len(joined(n, ","))) // 6)
    return f'TEXTJOIN(",",TRUE,SEQUENCE({n}))', joined(n, ",")


def t_substitute(rng, total):
    k = rng.choice((2, 3, 9))
    a = max(1, min(CAP, total // k))
    c, d = rng.choice(CHARS), rng.choice(CHARS)
    return f'SUBSTITUTE({rept(c, a)},"{c}",{rept(d, k)})', d * k * a


def t_regexreplace(rng, total):
    k = rng.choice((2, 3, 9))
    a = max(1, min(CAP, total // k))
    c, d = rng.choice(CHARS), rng.choice(CHARS)
    return f'REGEXREPLACE({rept(c, a)},"{c}",{rept(d, k)})', d * k * a


def t_replace(rng, total, name="REPLACE", chars=CHARS):
    a, b = split(rng, total)
    c, d = rng.choice(chars), rng.choice(chars)
    return f"{name}({rept(c, a)},1,0,{rept(d, b)})", d * b + c * a


def t_replaceb(rng, total):
    return t_replace(rng, total, "REPLACEB", ("x", "y"))


def t_arraytotext(rng, total):
    n = 1
    while len(joined(n, ", ")) < total and n < 200_000:
        n += max(1, (total - len(joined(n, ", "))) // 7)
    return f"ARRAYTOTEXT(SEQUENCE({n}))", joined(n, ", ")


def t_rept(rng, total):
    c = rng.choice(CHARS)
    return rept(c, total), c * total


def t_encodeurl(rng, total):
    c, width = rng.choice(((" ", 3), ("€", 9), ("ß", 6)))
    code = {" ": "%20", "€": "%E2%82%AC", "ß": "%C3%9F"}[c]
    n = max(1, min(CAP, total // width))
    return f"ENCODEURL({rept(c, n)})", code * n


def t_address(rng, total):
    n = max(1, min(CAP, total - 5))
    return f'ADDRESS(1,1,1,TRUE,{rept("x", n)})', "x" * n + "!$A$1"


def t_text(rng, total):
    n = max(1, min(CAP, total))
    return f'TEXT(1,{rept("0", n)})', "0" * (n - 1) + "1"


PRODUCERS = {
    "&": t_amp, "concat": t_concat, "concatenate": t_concatenate, "textjoin": t_textjoin,
    "substitute": t_substitute, "regexreplace": t_regexreplace, "replace": t_replace,
    "replaceb": t_replaceb, "arraytotext": t_arraytotext, "rept": t_rept, "encodeurl": t_encodeurl,
    "address": t_address, "text": t_text,
}
# Functions in functions/text/ whose result cannot be longer than 32,767 characters.
BOUNDED = {
    **dict.fromkeys(("findb", "lenb", "searchb", "code", "find", "search", "len", "unicode", "exact",
                     "value", "numbervalue", "regextest"), "a number or a boolean"),
    **dict.fromkeys(("leftb", "rightb", "midb", "left", "right", "mid", "textafter", "textbefore",
                     "textsplit", "regexextract", "t", "clean", "trim"), "substrings of a text argument"),
    **dict.fromkeys(("char", "unichar"), "one character"),
    **dict.fromkeys(("upper", "lower", "proper", "asc"),
                    "one character per argument character (graded below: UPPER of 32,767 ß is 32,767 long)"),
    **dict.fromkeys(("dollar", "fixed"), "a number with at most 127 decimals: a few hundred characters"),
    "valuetotext": "format 0 returns its argument; format 1 is #ERROR! in pristine and candidate (graded below)",
}

FIXED = [
    # The six CHIS-88 round-2 regressions (m9-verify-1 80b2ca4).
    ("text-cap-concat", '=LEN(CONCAT(REPT("x",32767),"x"))', [VALUE]),
    ("text-cap-concatenate", '=LEN(CONCATENATE(REPT("x",32767),"x"))', [VALUE]),
    ("text-cap-textjoin", '=LEN(TEXTJOIN(",",TRUE,SEQUENCE(100000)))', [VALUE]),
    ("text-cap-substitute", '=LEN(SUBSTITUTE(REPT("x",32767),"x","xx"))', [VALUE]),
    ("text-cap-replace", '=LEN(REPLACE(REPT("x",30000),1,0,REPT("y",30000)))', [VALUE]),
    ("text-cap-arraytotext", '=LEN(ARRAYTOTEXT(SEQUENCE(100000)))', [VALUE]),
    # At the cap and in characters, not bytes.
    ("rept-euro-at-cap", '=LEN(REPT("€",32767))', [num(CAP)]),
    ("rept-sz-past-bytes", '=LEN(REPT("ß",16384))', [num(16384)]),
    ("concat-euro-at-cap", '=LEN(CONCAT(REPT("€",20000),REPT("x",12767)))', [num(CAP)]),
    ("upper-sz-at-cap", '=LEN(UPPER(REPT("ß",32767)))', [num(CAP)]),
    ("lower-dotted-i-at-cap", '=LEN(LOWER(REPT("İ",32767)))', [num(CAP)]),
    ("asc-at-cap", '=LEN(ASC(REPT("ガ",32767)))', [num(CAP)]),
    ("valuetotext-strict-past-cap", '=LEN(VALUETOTEXT(REPT("x",32767),1))', [VALUE, ERROR]),
    ("text-at-cap", '=LEN(TEXT(1,REPT("0",32767)))', [num(CAP)]),
    ("concat-sequence-worker", "=LEN(CONCAT(SEQUENCE(9000)))", [VALUE]),
]


def expected(text, raw):
    n = len(text.encode("utf-16-le")) // 2
    if n > CAP:
        return [VALUE]
    return [["text", text]] if raw else [num(n)]


def generated(seed, count):
    rng = random.Random(seed)
    cases = []
    for name in sorted(PRODUCERS):
        mine = []
        for i in range(count):
            total = rng.choice((CAP - 1, CAP, CAP + 1, CAP + rng.randrange(2, 2000), rng.randrange(1, CAP),
                                rng.randrange(CAP, 4 * CAP)))
            formula, text = PRODUCERS[name](rng, total)
            raw = rng.random() < 0.25
            mine.append((f"gen-{name}-{i}", ("=" + formula) if raw else f"=LEN({formula})", expected(text, raw)))
        # Some producers round the requested length down (SUBSTITUTE repeats a whole number of
        # times), so a seed can land every draw on one side of the cap. The last case is redrawn
        # on the missing side, so each producer keeps cases on both sides (checked in controls).
        over = [c[2] == [VALUE] for c in mine]
        if name != "text" and count >= 2 and (all(over) or not any(over)):
            want_over = not over[0]
            for _ in range(100):
                total = rng.randrange(CAP + 10, 4 * CAP) if want_over else rng.randrange(1, CAP - 10)
                formula, text = PRODUCERS[name](rng, total)
                raw = rng.random() < 0.25
                if (expected(text, raw) == [VALUE]) == want_over:
                    mine[-1] = (f"gen-{name}-{count - 1}", ("=" + formula) if raw else f"=LEN({formula})",
                                expected(text, raw))
                    break
        cases += mine
    return cases


def text_functions():
    names = set()
    for path in TEXT_MODULE.glob("*.rs"):
        names |= set(re.findall(r"fn fn_([a-z0-9_]+)\(", path.read_text()))
    return names


def controls(cases):
    found = text_functions()
    unclassified = sorted(found - set(PRODUCERS) - set(BOUNDED))
    assert not unclassified, f"text functions not classified as producer or bounded: {unclassified}"
    stale = sorted((set(PRODUCERS) - {"&", "address"} | set(BOUNDED)) - found)
    assert not stale, f"classified functions missing from functions/text: {stale}"
    assert len(joined(100000, ", ")) == 688893 and len(joined(9000, "")) == 34893
    assert expected("x" * CAP, False) == [num(CAP)] and expected("€" * CAP, True) == [["text", "€" * CAP]]
    assert expected("x" * (CAP + 1), False) == [VALUE] and expected("😀" * 16384, False) == [VALUE]
    rng = random.Random(1)
    for name, make in PRODUCERS.items():
        for total in (1, CAP - 1, CAP, CAP + 1, 3 * CAP):
            formula, text = make(rng, total)
            assert formula.count("(") == formula.count(")") and text, (name, total)
    sides = {name: [len(c[2]) == 1 and c[2][0] == VALUE for c in cases if c[0].startswith(f"gen-{name}-")]
             for name in PRODUCERS if name != "text"}
    assert all(any(s) and not all(s) for s in sides.values()), \
        f"each producer needs cases on both sides of the cap: {sorted(k for k, s in sides.items() if all(s) or not any(s))}"


REPT_ARGS = re.compile(r'REPT\("(.)",([0-9]+)\)')


def rept_bytes_over(formula):
    """Pristine's REPT refuses len(text in UTF-8 bytes) x count > 32,767 (an Excel deviation:
    Excel counts characters), so its argument never reaches the producer."""
    return any(len(ch.encode()) * int(n) > CAP for ch, n in REPT_ARGS.findall(formula))


def pristine_model(cases):
    """The text model against pristine IronCalc: every case answers exactly as modelled, except
    where the cap ruling or pristine's byte-counted REPT is the documented difference."""
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = list(pool.map(lambda c: rc.pristine("native", [["A1", c[1]]], False), cases))
    wrong = []
    for (name, formula, want), (kind, out) in zip(cases, results):
        got = out.get("A1", rc.BLANK) if kind == "ok" else kind
        if got in want:
            continue
        longer = got[0] == "number" and rc.register.number(got[1]) > CAP if isinstance(got, list) else False
        longer = longer or (isinstance(got, list) and got[0] == "text" and len(got[1].encode("utf-16-le")) > 2 * CAP)
        if want == [VALUE] and longer:
            continue
        if got == VALUE and rept_bytes_over(formula):
            continue
        wrong.append(f"{name} {formula[:80]}: pristine {str(got)[:80]}, modelled {str(want)[:80]}")
    assert not wrong, "the text model disagrees with pristine: " + "; ".join(wrong[:5])


def run(case, target):
    _, formula, _ = case
    return rc.session(target, {"cells": {}, "formula": formula}, {"A1": None})


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--oracle-only", action="store_true")
    p.add_argument("--seed", type=int, default=int(os.environ.get("M9_SEED", "6505")))
    p.add_argument("--count", type=int, default=int(os.environ.get("M9_TEXT_CASES", "8")))
    args = p.parse_args()
    cases = FIXED + generated(args.seed, args.count)
    controls(cases)
    if args.oracle_only:
        rc.build_drivers()
        pristine_model(cases)
        print(f"M9 text-cap controls OK ({len(PRODUCERS)} producers, {len(BOUNDED)} bounded text functions, "
              f"{len(cases)} cases, seed {args.seed})")
        return 0
    jobs = [(c, t) for c in cases for t in rc.TARGETS]
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        results = dict(zip(((c[0], t) for c, t in jobs), pool.map(lambda j: run(*j), jobs)))
    failing = 0
    for case in cases:
        problems = grade(results[case[0], "native"], results[case[0], "wasm"], case[2])
        if problems:
            failing += 1
            print(f"FAIL {case[0]} {case[1][:90]}: {'; '.join(p[:300] for p in problems)}", flush=True)
    print(f"M9 text-cap candidate: {failing}/{len(cases)} cases failed (native, wasm; seed {args.seed})", flush=True)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
