"""Fixed oracle-first histories for authored entropy, implicit reads and appends."""

from dynamic import _add, _batch, _set, _surrogate


A, B, C, D, E = [(1, 1, c) for c in range(1, 6)]
B2, C2 = (1, 2, 2), (1, 2, 3)


def yearfrac(basis):
    # Both dates are in January 1900. At seeds 0 and 1 the distances between
    # the authored dates are six and eight days. Basis 4 revisits cloned args.
    raw = f"=YEARFRAC(10*RAND(),10*RAND(),{basis})"
    batches = []
    for i, (seed, days) in enumerate(((0, 6), (1, 8), (0, 6))):
        b = _batch([_set(A, raw)] if i == 0 else [],
                   [(A, days / (360 if basis == 4 else 365))], seed=seed, cone=1)
        b["oracle_ops"] = [_set(A, _surrogate(raw, A, seed))]
        batches.append(b)
    return dict(name=f"authored-rand-yearfrac-basis-{basis}", cells=[], batches=batches)


def criteria(label, raw, matched):
    return dict(name=f"implicit-criteria-{label}", cells=[], batches=[
        _batch([_set(A, raw), _set(B2, "7")], [(A, 0)], cone=1),
        _batch([_set(C2, "1")], [(A, matched)], cone=1),
        _batch([_set(D, "9")], [(A, matched)], cone=0),
        _batch([_set(C2, "")], [(A, 0)], cone=1),
    ])


def info(label, selector, inputs):
    return dict(name=f"append-info-{label}", cells=[], batches=[
        _batch([*inputs, _set(A, f"=INFO({selector})"), _set(C, "=A1+1")],
               [(A, 1), (C, 2)], cone=2),
        _batch([_add("Data")], [(A, 2), (C, 3)], cone=2),
    ])


def fixed_target(label, expr):
    readers = [(1, row, 4) for row in range(1, 4)]
    witnesses = [(p, 0) for p in readers]
    return dict(name=f"append-unchanged-indirect-{label}", cells=[], batches=[
        dict(_batch([_set(A, "0"), *[_set(p, "=SIN(INDIRECT(" + expr + "))") for p in readers]],
                    witnesses, cone=3), oracle_sines=3),
        # insert_sheet evaluates before the oracle's final evaluate().
        dict(_batch([_add("Data")], witnesses, cone=0), oracle_sines=6),
    ])


def new_binding():
    # Both indirect text and the direct syntax bind to the new sheet; the
    # indirect reader is subsequently moved to a second, initially missing tab.
    first, second = (2, 1, 1), (17, 1, 1)
    return dict(name="append-reparse-and-computed-selector", cells=[], batches=[
        _batch([_set(B, "Data"), _set(A, '=INDIRECT(CONCAT(B1,"!A1"))'),
                _set(C, "=IFERROR(Data!A1,9)"), _set(D, "=IFERROR(A1,-1)+C1")],
               [(A, "#REF!"), (C, 9), (D, 8)], cone=3),
        _batch([_add("Data")], [(A, 0), (C, 0), (D, 0)], cone=3),
        _batch([_set(first, "7")], [(A, 7), (C, 7), (D, 14)], cone=3),
        _batch([_set(B, "Next")], [(A, "#REF!"), (C, 7), (D, 6)], cone=2),
        _batch([dict(op="add_sheet", sheet_id=17, name="Next"), _set(second, "4")],
               [(A, 4), (C, 7), (D, 11)], cone=2),
        _batch([_set(first, "9")], [(A, 4), (C, 9), (D, 13)], cone=2),
    ])


def scenarios():
    yield yearfrac(4)
    yield yearfrac(3)
    yield criteria("offset-corner", "=COUNTIFS(B1:B2,7,OFFSET(C1,0,0),1)", 1)
    yield criteria("indirect-driver", '=SUMIF(C1,1,INDIRECT("B1:B2"))', 7)
    yield criteria("direct-control", "=COUNTIFS(B1:B2,7,C1,1)", 1)
    yield info("uppercase", '"NUMFILE"', [])
    yield info("selector", "B1", [_set(B, "numfile")])
    yield info("lowercase-control", '"numfile"', [])
    yield fixed_target("concat", 'CONCAT("A","1")')
    yield fixed_target("literal-control", '"A1"')
    yield new_binding()
