"""Cycle entry at a newly installed formula or a retargeted lazy reader."""

import random
from dynamic import _batch, _set


def scenarios():
    c1, d4, c3, d1, a2 = (1, 1, 3), (1, 4, 4), (1, 3, 3), (1, 1, 4), (1, 2, 1)
    batches = [_batch([_set(c1, "=D4"), _set(d4, "=D1+C3"), _set(c3, "=ISERROR(D1)")], []),
               _batch([_set(d1, "=C1")], [])]
    batches[1]["witness"] = [[*c3, ["boolean", True]]]
    for name, raw in (("if", "=IF(A4>0,SEQUENCE(2),C3)"),
                      ("let", "=LET(y,0,IF(A4>0,A4,C3))")):
        yield dict(name=f"install-{name}-anchor-above-existing-cycle", cells=[], batches=[
            *batches, dict(_batch([_set(a2, raw)], [(c3, "#CIRC!"), (a2, "#CIRC!")]),
                           expected_reasons=["cycle"])])
    for name, expr, before, after, active in (
        ("choose-enter", "=CHOOSE(E1,0,D1)", "1", "2", True),
        ("iferror-enter", "=IFERROR(1/E1,D1)", "1", "0", True),
        ("choose-dormant-indirect", "=CHOOSE(1,0,INDIRECT(E1))", "F1", "D1", False),
    ):
        inputs = [expr, "=D1", "=ISERROR(B1)", "=B1+C1", before]
        marker = (1, 1, 3)
        update = _batch([_set((1, 1, 5), after)], [])
        update["expected_reasons"] = ["cycle"] if active else []
        update["witness"] = [[*marker, ["boolean", True] if active else ["error", "#CIRC!"]]]
        yield dict(name=name, cells=[], batches=[
            _batch([_set((1, 1, c), raw) for c, raw in enumerate(inputs, 1)], [(marker, "#CIRC!")]),
            update])


def generated(seed):
    rng = random.Random(seed)
    sheets = {1: "Sheet1", 13: "West", 21: "East"}
    nodes = [(s, r, c) for s in sheets for r in (1, 2, 5) for c in (1, 3, 4, 7)]
    observer, guard, back, error, loop, plain = rng.sample(nodes, 6)

    def ref(p):
        return f"{sheets[p[0]]}!{chr(64+p[2])}{p[1]}"

    select = ref(guard)
    target = ref(loop)
    ops = [dict(op="add_sheet", sheet_id=s, name=n) for s, n in sheets.items() if s != 1]
    writes = [_set(guard, "1"), _set(back, f"={target}"), _set(error, f"=ISERROR({ref(back)})"),
              _set(loop, f"={ref(back)}+{ref(error)}"), _set(plain, str(rng.randrange(9)))]
    rng.shuffle(writes)
    batches = [_batch(ops + writes, [])]
    forms = [("CHOOSE", f"=CHOOSE({select},{ref(plain)},{target})", "2"),
             ("IFERROR", f"=IFERROR(1/{select},{target})", "0"),
             ("IF", f"=IF({select},{ref(plain)},{target})", "0")]
    rng.shuffle(forms)
    for _, formula, activate in forms:
        batches.extend([_batch([_set(observer, formula)], []),
                        _batch([_set(plain, str(rng.randrange(10, 20)))], []),
                        _batch([_set(guard, activate)], []), _batch([_set(guard, "1")], [])])
    return dict(name=f"lazy-reader-walk-{seed}", cells=[], batches=batches)
