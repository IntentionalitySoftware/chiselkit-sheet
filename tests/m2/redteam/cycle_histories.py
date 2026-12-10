"""Long, seeded histories mixing cross-sheet cycle entry, spills and INDIRECT."""

import random

from dynamic import _batch


SHEETS = {1: "Sheet1", 73: "Blue", 9: "Gold"}


def ref(p):
    s, r, c = p
    return f"{SHEETS[s]}!{chr(64+c)}{r}"


def put(p, raw):
    s, r, c = p
    return dict(op="set", sheet_id=s, row=r, col=c, input=raw)


def sheets():
    return [dict(op="add_sheet", sheet_id=s, name=n) for s, n in SHEETS.items() if s != 1]


def batch(*ops, install=False):
    out = dict(clock_ms=17, seed=23, ops=list(ops))
    if install:
        out["fallbacks"] = ["spill_shape_change"]
    return out


def generated(seed, index):
    rng = random.Random((seed << 32) + index)
    ids = tuple(SHEETS)
    nodes = [(s, r, c) for s in ids for r in (1, 3, 5) for c in (2, 3, 4)]
    rng.shuffle(nodes)
    selector = (9, 1, 8)
    pivot = nodes[0]
    ingress = nodes[1]
    exit_ = nodes[2]
    edits = []

    def expr():
        t, u = map(ref, rng.sample(nodes, 2))
        return rng.choice([f"={t}", f"=ISERROR({t})", f"=IFERROR({t},{u})",
                           f"={t}+{u}", f"=IF(ISERROR({t}),19,{u})", str(rng.randrange(8))])

    edits.extend(put(p, expr()) for p in nodes[3:])
    edits.extend([put(exit_, "6"), put(ingress, f"=IFERROR({ref(pivot)},4)"),
                  put(selector, ref(exit_)), put(pivot, f"=INDIRECT({ref(selector)})")])
    for i, s in enumerate(ids):
        anchor = (s, 8, 1)
        observed = rng.choice(nodes)
        edits.append(put(anchor, f"=SEQUENCE(2,1,IFERROR(N({ref(observed)}),7))"))
        edits.append(put((ids[(i+1) % 3], 7, 6), f"=ISERROR({ref((s, 9, 1))})"))
    rng.shuffle(edits)
    for i, s in enumerate(ids):
        edits.append(put((ids[(i+1) % 3], 7, 7), f"={ref((s, 9, 1))}+100"))
    batches = [batch(*sheets(), *edits, install=True)]
    for i in range(1, 16):
        writes = []
        if i % 4 == 1:
            writes.append(put(selector, ref(ingress)))
        elif i % 4 == 3:
            writes.append(put(selector, ref(exit_)))
        else:
            writes.append(put(selector, ref(rng.choice(nodes))))
        for p in rng.sample(nodes[3:], rng.randrange(1, 5)):
            writes.append(put(p, expr()))
        batches.append(batch(*writes))
    # Only the graph above row 6 is rewritten. The three 2x1 anchors read it,
    # but no path from the graph reads their spills. Verify each still spills
    # a number before disallowing shape-change fallbacks on later batches.
    return dict(name=f"multisheet-cycle-walk-{seed}-{index}", cells=[], batches=batches,
                numeric_children=[(s, 9, 1) for s in ids])


def scenarios(cases, seed):
    pivot, selector = (1, 5, 3), (9, 1, 8)
    anchor, child, reader = (9, 8, 1), (9, 9, 1), (1, 1, 6)
    install = [*sheets(), put(pivot, "=INDIRECT(Gold!H1)"),
               put(anchor, "=SEQUENCE(2,1,IFERROR(N(Blue!C3),7))"),
               put((9, 5, 2), "=Gold!C5"), put((73, 3, 3), "=ISERROR(Gold!B5)"),
               put((9, 5, 3), "=IFERROR(Gold!B5,Blue!C3)"), put(selector, "Gold!C5"),
               put(reader, "=Gold!A9+100")]
    entered = [(pivot, "#CIRC!"), (anchor, 1), (child, 2), (reader, 102)]
    exited = [(pivot, 0), (anchor, 7), (child, 8), (reader, 108)]
    yield dict(name="indirect-reentry-through-cross-sheet-spill-reader", cells=[], batches=[
        _batch(install, entered, fallback="spill_shape_change"),
        _batch([put(selector, "G1")], exited),
        _batch([put(selector, "Gold!C5")], entered),
    ])
    for index in range(cases):
        yield generated(seed, index)
