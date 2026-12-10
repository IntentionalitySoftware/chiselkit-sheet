"""Small certificate and anti-certificate controls; no candidate is involved."""

from . import graph_policy
from fixture_formula import dependencies


def selftest():
    def policy(old, edits, *, errors=(), clock=0, seed=0):
        def snapshot(raws, prior):
            return dict(sheets=[[1, "Sheet1"]], cells=[
                [1, 1, c, raw, ["error", "#CIRC!"] if prior and c in errors else ["blank"]]
                for c, raw in raws.items() if raw])
        ops = [dict(op="set", sheet_id=1, row=1, col=c, input=raw) for c, raw in edits.items()]
        history = [dict(ops=[], clock_ms=0, seed=0), dict(ops=[], clock_ms=3, seed=3, reject=True),
                   dict(ops=ops, clock_ms=clock, seed=seed)]
        return graph_policy(dict(batches=history), 2,
                            snapshot(old, True), snapshot({**old, **edits}, False))

    old = {1: "=ISERROR(B1)+E1", 2: "=C1", 3: "=D1", 4: "=B1"}
    assert policy(old, {5: "7"}, errors=(2, 3, 4)) == ({(1, 1, 1), (1, 1, 5)}, False, 1)
    assert policy(old, {6: "1"}, errors=(2, 3, 4)) == ({(1, 1, 6)}, False, 0)
    assert policy({1: "=B1", 2: "1"}, {1: "2", 2: "=A1"})[1:] == (False, 1)
    assert policy({1: "=IF(FALSE,B1,0)", 2: "=A1"}, {2: "=A1+1"})[1:] == (True, 2)
    assert policy({1: "=C1", 3: "1"}, {3: "2"}, errors=(1,))[1:] == (True, 1)
    assert policy(old, {1: '=IF(FALSE,C1,0)+E1+ISERROR(B1)'}, errors=(2, 3, 4)) == (
        {(1, 1, 1)}, True, 1)
    for arm in ("=IF(FALSE,A1,0)", "=CHOOSE(1,0,A1)", "=IFERROR(1,A1)"):
        assert policy(old, {6: arm}) == ({(1, 1, 6)}, True, 1)
        assert policy({**old, 1: "=G1"}, {6: arm}) == ({(1, 1, 6)}, False, 1)
        assert policy({**old, 6: arm}, {7: "=F1"})[1] is True
    assert policy({**old, 1: "=IF(E1,D1,0)", 5: "0"}, {5: "1"})[1:] == (True, 4)
    assert policy({**old, 1: "=IF(E1,D1,0)", 5: "1"}, {5: "2"})[1:] == (False, 1)
    assert policy({**old, 1: "=INDIRECT(E1)", 5: "D1"}, {5: "F1"})[1:] == (True, 4)
    common = {**old, 1: "=INDIRECT(E1)", 5: "F1", 6: "=B1", 7: "=B1"}
    assert policy(common, {5: "G1"})[1:] == (False, 1)
    assert policy(common, {5: "H1"})[1:] == (True, 6)
    assert policy({1: '=IF(TRUE,"RAND() B1",0)'}, {})[1:] == (False, 0)
    host = {1: "=LET(x,RAND(),x)", 2: "=A1", 4: "=TODAY()", 5: "=NOW()+D1"}
    assert policy(host, {}) == (set(), False, 0)
    assert policy(host, {}, seed=3) == ({(1, 1, 1), (1, 1, 2)}, False, 2)
    assert policy(host, {}, clock=3) == ({(1, 1, 4), (1, 1, 5)}, False, 2)
    blocked = {1: "=SEQUENCE(1,3,D1)", 2: "=B1", 4: "4", 5: "=C1"}
    assert policy(blocked, {4: "7"})[1:] == (False, 1)

    def refs(raw):
        return dependencies(raw, 1, {"other sheet": 73}, lambda _: 1)[0]
    assert refs("=SUM('Other sheet'!$B$2:(C3))") == {
        (73, r, c) for r in (2, 3) for c in (2, 3)}
    assert refs("=SUM(OFFSET(B2,0,D1))") == {(1, 1, 4), (1, 2, 3)}
    assert refs("=SUMIFS(A1:A2,B1,7)") == {(1, r, c) for r in (1, 2) for c in (1, 2)}
    assert refs('=SUMIF(B1,1,INDIRECT(CONCAT("A1",":A2")))') == refs("=SUMIFS(A1:A2,B1,1)")
    assert refs("=COUNTIFS(A1:A2,1,OFFSET(B1,0,0),1)") == refs("=SUMIFS(A1:A2,B1,1)")
