"""Check scratch-context decisions against stock values and hand-labelled direct reads."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from gate import build, check, run, wire
from integrity import CYCLE
from lineage import Referee, proof
from redteam_lineage import flag, tag


SHEETS = ((1, "Sheet1"), (7, "Tax Data"))


def at(col, row=1, sheet=7):
    return sheet, row, ord(col) - ord("A") + 1


A, B, J, K = map(at, "ABJK")
ROOT, NEXT = at("D", 5), at("E", 5)


@dataclass(frozen=True)
class Case:
    name: str
    formula: str
    edits: tuple
    value: int | str
    reads: tuple
    names: tuple = ()
    controls: tuple = ()
    constants: tuple = ()
    outside: bool = False
    flags: tuple = ()

    def scenario(self):
        writes = [(J, "71"), (K, "72"), *self.edits, (ROOT, self.formula)]
        return dict(sheets=SHEETS, names=self.names, steps=[
            dict(cells=[[*p, raw] for p, raw in writes], targets=[ROOT])])

    def freeze(self, oracle):
        scenario = self.scenario()
        snap, = run(oracle, scenario)
        check(not snap["parse_errors"], f"{self.name}: upstream parse error")
        ref = Labelled(scenario, snap, {ROOT: self.reads, **dict.fromkeys(self.constants, ())})
        for p, value in ((ROOT, tag(self.value)), *self.controls):
            check(ref.cell(p)[1] == value, f"{self.name} {p}: upstream {ref.cell(p)[1]} != {value}")
        last_tx = {tuple(edit[:3]): 1 for edit in scenario["steps"][0]["cells"]}
        return proof(ref, ROOT, last_tx)


class Labelled(Referee):
    def __init__(self, scenario, snap, edges):
        super().__init__(scenario, snap)
        self.edges = edges

    def direct(self, point):
        return self.edges[point] if point in self.edges else super().direct(point)


def cases():
    yield Case("position", "=IF(ROW()+COLUMN()=9,J1,K1)", (), 71, (J,), outside=True)
    yield Case("relative-offset", "=IF(SUM(OFFSET(D5,0,1))=9,J1,K1)",
               ((NEXT, "9"), (at("E", 5, 1), "0")), 71, (J, NEXT),
               flags=(flag(CYCLE, ROOT),))
    yield Case("named-own-sheet", "=IF(SUM(Amount)=9,J1,K1)",
               ((A, "E5"), (NEXT, "9"), (at("E", 5, 1), "0")), 71, (A, NEXT, J),
               names=(("Amount", "INDIRECT('Tax Data'!$A$1)"),))
    yield Case("relative-nested-selector", '=IF(SUM(INDIRECT(IF(A1,B1,"F5")))=9,J1,K1)',
               ((A, "=TRUE"), (B, '="E5"'), (NEXT, "9"), (at("F", 5), "0")),
               71, (A, B, NEXT, J))

    for name, text in (("range", "A1:A1"), ("nested", 'INDIRECT("A1")')):
        yield Case(f"indirect-{name}-text", f"=INDIRECT({text})",
                   ((A, '="J1"'),), 71, (A, J))
        # If conversion of the first argument fails, stock never asks for the mode.
        yield Case(f"indirect-{name}-error", f"=INDIRECT({text},B1)",
                   ((A, "=#N/A"), (B, "=1/0")), "#N/A", (A,), outside=True)
    yield Case("indirect-relative-r1c1", '=INDIRECT("R[-4]C[6]",FALSE)', (), 71, (J,),
               outside=True)

    expression = 'INDIRECT("A1")'
    for depth in range(1, 10):
        if depth >= 8:
            inputs = tuple((at("A", n), str(n + 1)) for n in range(1, depth + 1))
            yield Case(f"nested-depth-{depth}", f"=SUM({expression})", inputs, depth + 1,
                       tuple(p for p, _ in inputs))
        expression = f'INDIRECT("A"&SUM({expression}))'

    yield Case("spill-scalar-formula", "=IFERROR(SUM(A1#),K1)", ((A, "=3"),), 3, (A,),
               outside=True)
    yield Case("spill-one-cell-array", "=IFERROR(SUM(A1#),K1)", ((A, "=SEQUENCE(1,1)"),),
               1, (A,), outside=True)
    yield Case("array-predicate", "=IF(A1#,J1,K1)", ((A, "={TRUE,FALSE}"),),
               71, (A, B, J, K), constants=(A,), controls=((NEXT, tag(72)),), outside=True)
    # ISREF inspects the original expression: substituting its value or
    # resolved rectangle can reverse the result without any changed cells.
    yield Case("syntax-isref-indirect", '=IF(ISREF(INDIRECT("bad")),J1,K1)',
               (), 71, (J,), outside=True)
    yield Case("syntax-isref-spill", "=IF(ISREF(A1#),J1,K1)", ((A, "=SEQUENCE(2)"),),
               72, (K,), outside=True)
    yield Case("frozen-spill-text", '=IF(B1="007",J1,K1)', ((A, '={"x","007"}'),),
               71, (B, J), constants=(A,), controls=((B, ["text", "007"]),))
    yield Case("frozen-spill-boolean", "=IF(B1,J1,K1)", ((A, "={TRUE,FALSE}"),),
               72, (B, K), constants=(A,), controls=((B, ["boolean", False]),))
    yield Case("frozen-empty-string", '=IF(A1="",J1,K1)', ((A, '=""'),), 71, (A, J),
               controls=((A, ["text", ""]),))
    yield Case("frozen-formatted-number", "=IF(A1=1200,J1,K1)", ((A, "$1,200"),), 71, (A, J),
               controls=((A, tag(1200)),))
    for err in ("#N/A", "#REF!", "#NUM!", "#VALUE!"):
        handled = err == "#N/A"
        yield Case("frozen-spill-" + err.strip("#!").replace("/", "-").lower(),
                   "=IFNA(B1,J1)", ((A, f"={{1,{err}}}"),),
                   71 if handled else err, (B, J) if handled else (B,), constants=(A,),
                   controls=((B, ["error", err]),))

    yield Case("intersection-matches-column", "=IF(@Sheet1!C2:E2,J1,K1)",
               ((at("D", 2, 1), "1"),), 71, (at("D", 2, 1), J), outside=True)
    # At D5, upstream checks the row first: a same-row, multi-column range
    # has no intersection. Moving this same range off row 5 does select D.
    yield Case("intersection-same-row", "=IFERROR(@Sheet1!C5:E5,J1)",
               ((at("D", 5, 1), "12"),), 71, (J,), outside=True)


def compare(case, got, expected):
    if isinstance(got, str):
        if got != wire(expected):
            def reads(p):
                return next(n["reads"] for n in p["nodes"] if n["cell"] == p["target"])
            return f"exact proof differs; root reads {reads(json.loads(got))}, want {reads(expected)}"
        return None
    if not isinstance(got, dict) or not got.get("declined"):
        return "invalid exact outcome"
    if not case.outside:
        return f"declined an in-grammar exact trace: {got['declined']}"
    if isinstance(got.get("possible_error"), str) and got["possible_error"] and "possible" not in got:
        return None
    possible = got.get("possible", {})
    if possible.get("target") != expected["target"]:
        return "possible proof missing or wrong target"
    nodes = {tuple(n["cell"]): n for n in possible["nodes"]}
    for wanted in expected["nodes"]:
        p = tuple(wanted["cell"])
        n = nodes.get(p)
        if n is None:
            return f"possible proof omits known dependency {p}"
        if any(n.get(k) != wanted[k] for k in ("value", "formula", "last_tx")):
            return f"possible proof disagrees with stock metadata for {p}"
        known = set(map(tuple, wanted["reads"]))
        definite = set(map(tuple, n["reads"]))
        maybe = set(map(tuple, n["possible_reads"]))
        if n.get("certainty") not in ("exact", "conservative") or (
                n["certainty"] == "exact" and (maybe or definite != known)):
            return f"{p}: missing or incorrect certainty"
        if not definite <= known <= definite | maybe:
            return f"{p}: confirmed {definite}, possible {maybe}, known {known}"
    return None


def main():
    all_cases = {c.name: c for c in cases()}
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", nargs="+", choices=["debug", "release"], default=["debug", "release"])
    p.add_argument("--oracle-only", action="store_true")
    p.add_argument("--case", choices=all_cases, action="append")
    args = p.parse_args()
    chosen = [all_cases[n] for n in args.case or all_cases]
    expected = {}
    for profile in args.profile:
        oracle = build(profile, "oracle")
        expected[profile] = {c.name: c.freeze(oracle) for c in chosen}
        print(f"{profile}: {len(chosen)} stock context controls passed", flush=True)
    if args.oracle_only:
        return
    failed = 0
    with TemporaryDirectory() as tmp:
        for profile in args.profile:
            exe = build(profile, "candidate")
            for c in chosen:
                scenario = c.scenario()
                replay = {**scenario, "steps": [dict(cells=[], targets=[ROOT])]}
                db = Path(tmp, f"{profile}-{c.name}.sqlite")
                for mode, src in (("record", scenario), ("replay", replay)):
                    try:
                        row, = run(exe, src, mode, db)
                        got, = row["proofs"]
                        error = compare(c, got, expected[profile][c.name])
                        if row["flags"] != wire(c.flags):
                            error = "; ".join(filter(None, (error, f"flags {row['flags']} != {wire(c.flags)}")))
                    except subprocess.CalledProcessError as e:
                        error = f"candidate exited {e.returncode}"
                    if error:
                        failed += 1
                        print(f"FAIL {profile} {c.name} {mode}: {error}", flush=True)
    check(not failed, f"round 3 context: {failed} failing comparisons")


if __name__ == "__main__":
    main()
