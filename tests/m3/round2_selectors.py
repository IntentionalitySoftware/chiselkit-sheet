"""Oracle-first branch witnesses, inactive self edges, and reference-valued CHOOSE."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from gate import build, check, run, wire
from integrity import CYCLE, ORPHAN
from lineage import Referee, proof
from redteam_lineage import case, flag, freeze, obs, step, tag


def addr(col, row=1):
    return 1, row, ord(col) - ord("A") + 1


YES, NO, TARGET = addr("J"), addr("K"), addr("Z")


class BranchReferee(Referee):
    def __init__(self, scenario, snapshot, active):
        super().__init__(scenario, snapshot)
        self.active = active

    def direct(self, point):
        return self.active if point == TARGET else super().direct(point)


@dataclass(frozen=True)
class Branch:
    name: str
    formula: str
    inputs: tuple
    want: int | str
    outside: bool = False

    def scenario(self):
        # J/K have distinct values. Replace only dormant arms by Z1 in tx 2.
        first = self.formula.format(y="J1", n="K1")
        second = self.formula.format(y="J1" if self.want == 701 else "Z1",
                                     n="K1" if self.want == 702 else "Z1")
        edits = [[*addr(chr(65 + i)), raw] for i, raw in enumerate(self.inputs)]
        if "{y}" in self.formula:
            edits.append([*YES, "701"])
        if "{n}" in self.formula:
            edits.append([*NO, "702"])
        steps = [dict(cells=[*edits, [*TARGET, first]], targets=[TARGET])]
        if first != second:
            steps.append(dict(cells=[[*TARGET, second]], targets=[TARGET]))
        return dict(sheets=[[1, "Sheet1"]], names=[], steps=steps)

    def freeze(self, oracle):
        scenario = self.scenario()
        reads = {addr(chr(65 + i)) for i in range(len(self.inputs))}
        if self.want in (701, 702):
            reads.add(YES if self.want == 701 else NO)
        frozen = []
        last_tx = {tuple(edit[:3]): 1 for edit in scenario["steps"][0]["cells"]}
        for tx, snap in enumerate(run(oracle, scenario), 1):
            ref = BranchReferee(scenario, snap, reads)
            raw, value, formula = ref.cell(TARGET)
            check(formula and not snap["parse_errors"] and value == tag(self.want),
                  f"{self.name} tx{tx} control {raw}: oracle {value} != {tag(self.want)}")
            # Only the hand-labeled target is new grammar. Upstream supplies all
            # values, and the existing referee walks any formula-valued inputs.
            ps = [wire(proof(ref, TARGET, last_tx))]
            frozen.append((ps, wire([])))
        return scenario, frozen


def branches():
    # Each mentioned A/B input is an eager operand or evaluated selector.
    # Guards that return an error must read neither result arm.
    guards = [
        ("if-zero", "A1", ("0",), 702),
        ("if-bool-text", 'A1', ('="tRuE"',), 701),
        ("if-invalid-text", 'A1', ('="no"',), "#VALUE!"),
        ("if-blank", "A1", ("",), 702),
        ("sum-range", "SUM(A1:B1)=3", ("TRUE", "3"), 701),
        ("sum-partial-rounding", "SUM(1e16,A1:B1)=0", ("-1e16", "1"), 701),
        ("sum-scalar", 'SUM(A1,"2",TRUE)=6', ("3",), 701),
        ("sum-invalid-text", 'SUM(A1,"no")', ("3",), "#VALUE!"),
        ("sum-error", "SUM(A1)", ("=1/0",), "#DIV/0!"),
        ("sum-overflow", "SUM(A1,A1)", ("1e308",), "#NUM!"),
        ("min-ref-bool", "MIN(A1,7)=7", ("TRUE",), 701),
        ("min-inline-text", 'MIN(A1,"-7")=-7', ("5",), 701),
        ("min-invalid-text", 'MIN(A1,"no")', ("5",), "#VALUE!"),
        ("max-ref-text", "MAX(A1,-7)=-7", ('="9"',), 701),
        ("max-inline-bool", "MAX(A1,TRUE)=1", ("-7",), 701),
        ("max-error", "MAX(A1)", ("=#N/A",), "#N/A"),
        ("average-numbers", "AVERAGE(A1:B1)=5", ("2", "8"), 701),
        ("average-running-rounding", "AVERAGE(1e16,A1:B1)>0", ("-1e16", "1"), 701),
        ("average-ref-bool", "AVERAGE(A1,8)=8", ("TRUE",), 701),
        ("average-range-text", "AVERAGE(A1:B1)=8", ('="9"', "8"), 701),
        ("average-inline-bool", "AVERAGE(A1,TRUE)=2", ("3",), 701),
        ("average-inline-text", 'AVERAGE(A1,"5")=4', ("3",), 701),
        ("average-text-only", "AVERAGE(A1)", ('="no"',), "#DIV/0!"),
        ("average-invalid-text", 'AVERAGE(A1,"no")', ("3",), "#VALUE!"),
        ("average-overflow", "AVERAGE(A1,A1)", ("1e308",), "#NUM!"),
        ("abs-bool", "ABS(A1)=1", ("TRUE",), 701),
        ("abs-text", "ABS(A1)=3.5", ('="-3.5"',), 701),
        ("abs-bad-text", "ABS(A1)", ('="no"',), "#VALUE!"),
        ("abs-error", "ABS(A1)", ("=1/0",), "#DIV/0!"),
        ("round-negative-tie", "ROUND(A1,1)=-1.3", ("-1.25",), 701),
        ("round-fraction-digits", "ROUND(A1,-1.9)=130", ("125",), 701),
        ("round-decimal-tie", "ROUND(A1,2)=2.68", ("2.675",), 701),
        ("round-near-tie", "ROUND(A1,0)=1", ("0.49999999999999994",), 701),
        ("round-extreme-scale", "ROUND(A1,-400)=0", ("-17",), 701),
        ("round-text-digits", 'ROUND(A1,"1")=3.2', ("3.16",), 701),
        ("round-error", "ROUND(A1,#N/A)", ("19",), "#N/A"),
        ("and-text-reference", "AND(A1,TRUE)", ('="false"',), 701),
        ("and-text-scalar", 'AND(A1,"false")', ("1",), 702),
        ("and-empty-arg", "AND(A1,)", ("1",), 701),
        ("and-error", "AND(A1,#N/A)", ("FALSE",), "#N/A"),
        ("or-text-reference", "OR(A1,FALSE)", ('="true"',), 702),
        ("or-text-scalar", 'OR(A1,"true")', ("0",), 701),
        ("or-no-logicals", "OR(A1)", ('="no"',), "#VALUE!"),
        ("or-error", "OR(A1,#DIV/0!)", ("TRUE",), "#DIV/0!"),
        ("not-bool-text", "NOT(A1)", ('="FaLsE"',), 701),
        ("not-bad-text", "NOT(A1)", ('="7"',), "#VALUE!"),
        ("not-empty", "NOT(A1)", ("",), 701),
        ("power-odd-root", "A1^(1/3)=-2", ("-8",), 701),
        ("power-zero-zero", "A1^0", ("0",), "#NUM!"),
        ("power-overflow", "A1^2", ("1e200",), "#NUM!"),
        ("arithmetic-coercion", "(A1*2+3-1)/2=4", ('="3"',), 701),
        ("add-overflow", "A1+A1", ("1e308",), "#NUM!"),
        ("multiply-overflow", "A1*A1", ("1e200",), "#NUM!"),
        ("divide-overflow", "A1/1e-200", ("1e200",), "#NUM!"),
        ("negative-percent", "(-A1)%=-0.125", ("12.5",), 701),
        ("error-order", "A1/#N/A", ("=1/0",), "#DIV/0!"),
        ("compare-case", 'A1="abc"', ('="AbC"',), 701),
        ("compare-types", 'A1<"0"', ("123",), 701),
        ("compare-blank", 'A1=""', ("",), 701),
        ("compare-decimal", "A1=0.3", ("=0.1+0.2",), 701),
        ("concat-bool", '(A1&"x")="TRUEx"', ("TRUE",), 701),
    ]
    for name, guard, inputs, want in guards:
        yield Branch(name, f"=IF({guard},{{y}},{{n}})", inputs, want)

    for name, formula, inputs, want in [
        ("multiply-overflow-one-cell", "IF(1E200*1E200,Z1,17)", (), "#NUM!"),
        ("choose-truncate", "CHOOSE(A1,{y},{n})", ("1.99",), 701),
        ("choose-text-index", "CHOOSE(A1,{y},{n})", ('="2"',), 702),
        ("choose-bool-index", "CHOOSE(A1,{y},{n})", ("TRUE",), 701),
        ("choose-zero", "CHOOSE(A1,{y},{n})", ("0",), "#VALUE!"),
        ("choose-error", "CHOOSE(A1,{y},{n})", ("=#N/A",), "#N/A"),
        ("iferror-skip", "IFERROR(IF(A1,{y},1/0),{n})", ("1",), 701),
        ("iferror-catch", "IFERROR(IF(A1,{y},1/0),{n})", ("0",), 702),
        ("ifna-skip", "IFNA(IF(A1,{y},#N/A),{n})", ("1",), 701),
        ("ifna-catch", "IFNA(IF(A1,{y},#N/A),{n})", ("0",), 702),
        ("ifna-pass-error", "IFNA(IF(A1,{y},1/0),{n})", ("0",), "#DIV/0!"),
        ("ifna-offset-error", "IFERROR(IFNA(OFFSET(B1,A1,0),{y}),{n})", ("=#N/A",), 701),
        ("ifna-indirect-error", "IFERROR(IFNA(INDIRECT(A1),{y}),{n})", ("=#N/A",), 701),
        ("ifna-choose-offset-error", "IFERROR(IFNA(OFFSET(CHOOSE(A1,B1,C1),1,0),{y}),{n})",
         ("=#N/A",), 701),
        ("ifs-first", "IFS(A1,{y},#N/A,{n})", ("TRUE",), 701),
        ("ifs-next", 'IFS(A1,{y},"TrUe",{n})', ("FALSE",), 702),
        ("ifs-no-match", "IFS(A1,{y},FALSE,{n})", ("FALSE",), "#N/A"),
        ("ifs-condition-error", "IFS(A1,{y},#DIV/0!,{n})", ("FALSE",), "#DIV/0!"),
        ("switch-text-case", 'SWITCH(A1,"ABC",{y},{n})', ('="aBc"',), 701),
        ("switch-default", 'SWITCH(A1,"1",{y},{n})', ("1",), 702),
        ("switch-case-error", "SWITCH(A1,#N/A,{y},{n})", ("1",), "#N/A"),
        ("switch-subject-error", "SWITCH(A1,0,{y},{n})", ("=1/0",), "#DIV/0!"),
        ("min-zero-args", "IFERROR(MIN(),{n})", (), 0),
        ("max-zero-args", "IFERROR(MAX(),{n})", (), 0),
    ]:
        yield Branch(name, "=" + formula, inputs, want)

    for name, bad in [
        ("if", "IF(1,{y},{n},0)"), ("ifs", "IFS(1,{y},{n})"),
        ("switch", "SWITCH({y},{n})"), ("choose", "CHOOSE({y})"),
        ("iferror", "IFERROR({y},{n},0)"), ("ifna", "IFNA({y},{n},0)"),
        ("not", "NOT({y},{n})"), ("round", "ROUND({y})"), ("abs", "ABS({y},{n})"),
    ]:
        yield Branch(f"{name}-bad-arity", "=" + bad, (), "#ERROR!")

    yield Branch("outside-isnumber", "=IF(ISNUMBER(A1),{y},{n})", ("3",), 701, True)
    yield Branch("outside-len", "=IF(LEN(A1)=0,{y},{n})", ('="x"',), 702, True)
    yield Branch("outside-match", "=IF(MATCH(3,A1:A1,0)=1,{y},{n})", ("3",), 701, True)
    yield Branch("outside-array-sum", "=IF(SUM(SEQUENCE(A1))=3,{y},{n})", ("2",), 701, True)
    yield Branch("outside-formatted", "=IF(ABS(A1)=1200,{y},{n})", ('="$1,200"',), 701, True)


def references():
    index = addr("A")
    b2, c2, e2, f2 = (addr(col, 2) for col in "BCEF")
    b3, c3, e3, f3 = (addr(col, 3) for col in "BCEF")
    values = [(b2, "2"), (c2, "3"), (e2, "4"), (f2, "1"),
              (b3, "7"), (c3, "4"), (e3, "8"), (f3, "3")]
    yield case("choose-sum-reference",
               step([(index, "1.9"), (TARGET, "=SUM(CHOOSE(A1,B2:C2,E2:F2))"), *values],
                    [obs(TARGET, 5, index, b2, c2)], flags=[flag(ORPHAN, b3, c3)]),
               step([(index, "2")], [obs(TARGET, 5, index, e2, f2)], flags=[flag(ORPHAN, e3, f3)]),
               step([(index, "0")], [obs(TARGET, "#VALUE!", index)], flags=[]))
    yield case("choose-scalar-is-not-a-sum-range",
               step([(index, "1"), (TARGET, "=SUM(CHOOSE(A1,B2,B2+0))"), *values],
                    [obs(TARGET, 2, index, b2)], flags=[flag(ORPHAN, b3)]),
               step([(index, "2")], [obs(TARGET, 2, index, b2)], flags=[]))
    yield case("choose-nested-index",
               step([(index, "1"), (TARGET, "=SUM(CHOOSE(CHOOSE(2,Z1,A1+0),B2:C2,E2:F2))"), *values],
                    [obs(TARGET, 5, index, b2, c2)], flags=[flag(ORPHAN, b3, c3)]),
               step([(index, "2")], [obs(TARGET, 5, index, e2, f2)], flags=[flag(ORPHAN, e3, f3)]))
    yield case("choose-offset-base",
               step([(index, "1"), (TARGET, "=SUM(OFFSET(CHOOSE(A1,B2:C2,E2:F2),1,0))"), *values],
                    [obs(TARGET, 11, index, b3, c3)], flags=[flag(ORPHAN, b2, c2)]),
               step([(index, "2")], [obs(TARGET, 11, index, e3, f3)], flags=[flag(ORPHAN, e2, f2)]))
    yield case("choose-offset-self-as-coordinate",
               step([(index, "1"), (TARGET, "=SUM(OFFSET(CHOOSE(A1,Z1,B2),1,0))"), (addr("Z", 2), "7")],
                    [obs(TARGET, 7, index, addr("Z", 2))], flags=[]))
    yield case("choose-active-self-and-recovery",
               step([(index, "2"), (TARGET, "=CHOOSE(A1,Z1,17)")], [obs(TARGET, 17, index)], flags=[]),
               step([(index, "1")], [obs(TARGET, "#CIRC!", index, TARGET)], flags=[flag(CYCLE, TARGET)]),
               step([(index, "2")], [obs(TARGET, 17, index)], flags=[]))


def exact_differences(rows, expected):
    for tx, (row, (ps, flags)) in enumerate(zip(rows, expected, strict=True), 1):
        if row["flags"] != flags:
            yield f"tx {tx} flags {row['flags']} != {flags}"
        for got, want in zip(row["proofs"], ps, strict=True):
            if got != want:
                def summary(raw):
                    nodes = json.loads(raw)["nodes"]
                    target = next(n for n in nodes if n["cell"] == list(TARGET))
                    return {"value": target["value"], "reads": target["reads"], "nodes": len(nodes)}
                yield f"tx {tx} proof mismatch (summaries: {summary(got)} != {summary(want)})"


def outside_differences(rows, expected):
    """Permit an explicitly conservative superset, but never an unqualified false SCC."""
    for tx, (row, (ps, _)) in enumerate(zip(rows, expected, strict=True), 1):
        for f in json.loads(row["flags"]):
            if f["kind"] == CYCLE and list(TARGET) in f["cells"] and f.get("certainty") != "possible":
                yield f"tx {tx} confirmed cycle despite dormant self arm: {f}"
        actual, = (json.loads(p) for p in row["proofs"])
        node = next(n for n in actual["nodes"] if n["cell"] == list(TARGET))
        want = next(n for n in json.loads(ps[0])["nodes"] if n["cell"] == list(TARGET))
        if node["value"] != want["value"] or node["formula"] != want["formula"]:
            yield f"tx {tx} target does not match upstream"
        confirmed = set(map(tuple, node["reads"]))
        wanted = set(map(tuple, want["reads"]))
        possible = set(map(tuple, node.get("possible_reads", [])))
        if not wanted <= confirmed | possible:
            yield f"tx {tx} omits an upstream-selected read"
        if confirmed - wanted and node.get("certainty") != "conservative":
            yield f"tx {tx} unlabeled extra reads: {sorted(confirmed - wanted)}"


def main():
    bs = {b.name: b for b in branches()}
    refs = dict(references())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", nargs="+", choices=["debug", "release"], default=["debug", "release"])
    parser.add_argument("--case", choices=[*bs, *refs], action="append")
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    names = args.case or [*bs, *refs]
    frozen = {}
    for profile in args.profile:
        oracle = build(profile, "oracle")
        for name in names:
            if name in bs:
                frozen[profile, name] = bs[name].freeze(oracle)
            else:
                scenario, controls = refs[name]
                frozen[profile, name] = scenario, freeze(name, oracle, scenario, controls)
        print(f"{profile}: {len(names)} upstream histories match controls", flush=True)
    if args.oracle_only:
        return
    total = 0
    with TemporaryDirectory() as tmp:
        for profile in args.profile:
            exe = build(profile, "candidate")
            failed = 0
            for name in names:
                scenario, expected = frozen[profile, name]
                db = Path(tmp, f"{profile}-{name}.sqlite")
                replay = {**scenario, "steps": [{**step, "cells": []} for step in scenario["steps"]]}
                for mode, src in (("record", scenario), ("replay", replay)):
                    rows = run(exe, src, mode, db)
                    diff = outside_differences if name in bs and bs[name].outside else exact_differences
                    errors = list(diff(rows, expected))
                    if errors:
                        failed += 1
                        print(f"FAIL {profile} {name} {mode}: {'; '.join(errors)}", flush=True)
            print(f"{profile}: {failed}/{len(names) * 2} failing selector history/mode comparisons", flush=True)
            total += failed
    check(not total, f"round 2 selectors: {total} failures")


if __name__ == "__main__":
    main()
