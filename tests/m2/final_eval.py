"""Fixed oracle-first histories for authored entropy, implicit reads and appends."""

from dynamic import _add, _batch, _set


A, B, C, D, E = [(1, 1, c) for c in range(1, 6)]
B2, C2 = (1, 2, 2), (1, 2, 3)


def yearfrac(basis):
    # Basis 3 uses the first two draws. Basis 4 calls DAYS360 on cloned
    # arguments, which draw AGAIN from the same transaction stream.
    raw = f"=YEARFRAC(10*RAND(),10*RAND(),{basis})"
    batches = []
    # At seed 0 these pairs have serials (8,4) and (0,9). DAYS360
    # normalizes day 31 of the prior month to 30 for the European method.
    for i, seed in enumerate((0, 1, 0)):
        days = (8, 5)[seed] if basis == 4 else (4, 2)[seed]
        batches.append(_batch([_set(A, raw)] if i == 0 else [],
                              [(A, days / (360 if basis == 4 else 365))], seed=seed))
    return dict(name=f"authored-rand-yearfrac-basis-{basis}", seeded=True, cells=[], batches=batches)


def criteria(label, raw, matched):
    return dict(name=f"implicit-criteria-{label}", cells=[], batches=[
        _batch([_set(A, raw), _set(B2, "7")], [(A, 0)]),
        _batch([_set(C2, "1")], [(A, matched)]),
        _batch([_set(D, "9")], [(A, matched)]),
        _batch([_set(C2, "")], [(A, 0)]),
    ])


def info(label, selector, inputs):
    return dict(name=f"append-info-{label}", cells=[], batches=[
        _batch([*inputs, _set(A, f"=INFO({selector})"), _set(C, "=A1+1")],
               [(A, 1), (C, 2)]),
        _batch([_add("Data")], [(A, 2), (C, 3)]),
    ])


def fixed_target(label, expr):
    readers = [(1, row, 4) for row in range(1, 4)]
    witnesses = [(p, 0) for p in readers]
    return dict(name=f"append-unchanged-indirect-{label}", cells=[], batches=[
        _batch([_set(A, "0"), *[_set(p, "=SIN(INDIRECT(" + expr + "))") for p in readers]],
                    witnesses),
        # insert_sheet evaluates before the oracle's final evaluate().
        _batch([_add("Data")], witnesses),
    ])


def new_binding():
    # Both indirect text and the direct syntax bind to the new sheet; the
    # indirect reader is subsequently moved to a second, initially missing tab.
    first, second = (2, 1, 1), (17, 1, 1)
    return dict(name="append-reparse-and-computed-selector", cells=[], batches=[
        _batch([_set(B, "Data"), _set(A, '=INDIRECT(CONCAT(B1,"!A1"))'),
                _set(C, "=IFERROR(Data!A1,9)"), _set(D, "=IFERROR(A1,-1)+C1")],
               [(A, "#REF!"), (C, 9), (D, 8)]),
        _batch([_add("Data")], [(A, 0), (C, 0), (D, 0)]),
        _batch([_set(first, "7")], [(A, 7), (C, 7), (D, 14)]),
        _batch([_set(B, "Next")], [(A, "#REF!"), (C, 7), (D, 6)]),
        _batch([dict(op="add_sheet", sheet_id=17, name="Next"), _set(second, "4")],
               [(A, 4), (C, 7), (D, 11)]),
        _batch([_set(first, "9")], [(A, 4), (C, 9), (D, 13)]),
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
