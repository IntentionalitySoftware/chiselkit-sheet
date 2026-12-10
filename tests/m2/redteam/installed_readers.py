"""Installing an anchor can change cycle marks outside its downstream cone."""

from dynamic import _batch, _set


def scenarios():
    c1, d4, c3, d1, a2 = (1, 1, 3), (1, 4, 4), (1, 3, 3), (1, 1, 4), (1, 2, 1)
    batches = [_batch([_set(c1, "=D4"), _set(d4, "=D1+C3"), _set(c3, "=ISERROR(D1)")], []),
               _batch([_set(d1, "=C1")], [])]
    batches[1]["witness"] = [[*c3, ["boolean", True]]]
    for name, raw in (("if", "=IF(A4>0,SEQUENCE(2),C3)"),
                      ("let", "=LET(y,0,IF(A4>0,A4,C3))")):
        yield dict(name=f"install-{name}-anchor-above-existing-cycle", cells=[], batches=[
            *batches, _batch([_set(a2, raw)], [(c3, "#CIRC!"), (a2, "#CIRC!")])])
