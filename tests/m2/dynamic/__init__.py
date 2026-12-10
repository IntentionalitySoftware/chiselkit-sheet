"""Dynamic M2 oracle histories (all coordinates are one-based).

Clock: pass each batch's Unix epoch milliseconds to the pinned native oracle's
``ironcalc_base::mock_time::set_mock_time`` on the thread that evaluates it.
In UTC, truncate milliseconds / 1000 toward zero. NOW is the integer day since
1899-12-30 plus seconds since that midnight / 86400; TODAY is its floor.

RAND: x = unsigned seed. For word in (sheet_id, row, col, site), replace x by
SplitMix64(x XOR word), including SplitMix64's initial add each time. Site is
the zero-based left-to-right ordinal of the RAND call in the formula (not the
evaluation order). The result is the top 53 bits of x times 2^-53. No tx id,
clock, process state, traversal order or mutable stream participates. A full
recalc/restart in one batch must obtain the same value. All operations wrap
at 64 bits. See rand_value for the constants. Test vector: (seed
0x123456789abcdef, sheet 1, row 1, col 3, site 0) yields f64 bits
0x3fe8d7effd5b0dbc.

The oracle has no RNG injection point. Replace ONLY the entropy-producing
calls, ONLY in oracle_ops, by round-tripping binary64 decimal literals. Keep
their operators, dependencies and consumers live in the real upstream model.
The separate range probe intentionally invokes the actual upstream RAND twice.
"""

import struct


_MASK = (1 << 64) - 1
_CLOCK = 1_704_153_599_999  # 2024-01-01T23:59:59.999Z


def rand_value(seed, sheet_id, row, col, site):
    x = seed
    for word in (sheet_id, row, col, site):
        z = ((x ^ word) + 0x9E3779B97F4A7C15) & _MASK
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _MASK
        x = z ^ (z >> 31)
    return (x >> 11) / (1 << 53)


def _set(cell, raw):
    sheet, row, col = cell
    return dict(op="set", sheet_id=sheet, row=row, col=col, input=raw)


def _add(name):
    return dict(op="add_sheet", sheet_id=2, name=name)


def _w(cell, value):
    if value is None:
        wire = ["blank"]
    elif isinstance(value, (float, int)):
        wire = ["number", struct.pack(">d", value).hex()]
    else:
        wire = ["error", value]
    return [*cell, wire]


def _batch(ops, outcomes, *, clock=_CLOCK, seed=0, fallback=None, cone=None):
    batch = dict(ops=ops, clock_ms=clock, seed=seed,
                 witness=[_w(cell, value) for cell, value in outcomes])
    if fallback:
        batch["fallbacks"] = [fallback]
    if cone is not None:
        batch["cone"] = cone
    return batch


def _grid(sheets, rows, cols):
    return [[s, r, c] for s in range(1, sheets + 1) for r in range(1, rows + 1)
            for c in range(1, cols + 1)]


def _spill():
    height, start, anchor = (1, 1, 1), (1, 1, 2), (1, 1, 3)
    d1, d2, d3, d4 = [(1, r, 4) for r in range(1, 5)]
    c2, c3, c4 = [(1, r, 3) for r in range(2, 5)]
    total, below = (2, 1, 1), (2, 1, 2)
    shape = "spill_shape_change"
    batches = [
        _batch([_add("Data"), _set(height, "1"), _set(start, "10"),
                _set(anchor, "=SEQUENCE(A1,2,B1,3)"),
                _set(total, "=SUM(Sheet1!C1:D4)"), _set(below, "=Sheet1!D3+1")],
               [(anchor, 10), (d1, 13), (d2, None), (total, 23), (below, 1)],
               fallback=shape),
        _batch([_set(height, "3")],
               [(anchor, 10), (c2, 16), (d2, 19), (c3, 22), (d3, 25),
                (total, 105), (below, 26)], fallback=shape),
        _batch([_set(start, "20")],
               [(c2, 26), (d3, 35), (total, 165), (below, 36)], cone=3),
        _batch([_set(height, "1")],
               [(c2, None), (d2, None), (c3, None), (d3, None),
                (anchor, 20), (d1, 23), (total, 43), (below, 1)], fallback=shape),
        _batch([_set(d4, "99")], [(total, 142), (anchor, 20)], cone=1),
        _batch([_set(height, "4")],
               [(anchor, "#SPILL!"), (d1, None), (c4, None), (d4, 99),
                (total, "#SPILL!")], fallback=shape),
        _batch([_set(d4, "")],
               [(anchor, 20), (c4, 38), (d4, 41), (total, 244), (below, 36)],
               fallback=shape),
    ]
    return dict(name="spill-rectangle-live-and-vacated", batches=batches, cells=_grid(2, 5, 5))


def _cycles():
    a, b = (1, 1, 1), (1, 1, 2)
    d, leaf = (2, 1, 1), (2, 2, 1)
    circ = "#CIRC!"
    return dict(name="add-sheet-cross-sheet-cycle-and-recovery", cells=_grid(2, 3, 3),
                batches=[
                    _batch([_set(a, "2"), _set(b, "=A1+1")], [(b, 3)], cone=1),
                    _batch([_add("Data"), _set(d, "=Sheet1!B1*2"), _set(leaf, "=A1+1")],
                           [(d, 6), (leaf, 7)], cone=2),
                    dict(_batch([_set(a, "=Data!A1+1")],
                                [(a, circ), (b, circ), (d, circ), (leaf, circ)], cone=4),
                         cycle=True),
                    _batch([_set(d, "7")], [(a, 8), (b, 9), (d, 7), (leaf, 8)], cone=3),
                    _batch([_set(a, "2"), _set(d, "=Sheet1!B1*2")],
                           [(a, 2), (b, 3), (d, 6), (leaf, 7)], cone=3),
                ])


def _surrogate(raw, cell, seed):
    # These fixture formulas contain only ordinary numeric RAND() calls, never
    # this token in a string or name. This is not a spreadsheet formula parser.
    chunks = raw.split("RAND()")
    return chunks[0] + "".join(repr(rand_value(seed, *cell, i)) + rest
                                for i, rest in enumerate(chunks[1:]))


def _volatile():
    now, today, a, pair, probe, counter, branch = [(1, 1, c) for c in range(1, 8)]
    b, cross, link = (1, 2, 3), (2, 1, 3), (2, 1, 4)
    formulas = {
        a: "=RAND()", b: "=RAND()", pair: "=RAND()-RAND()+C1", cross: "=RAND()",
        branch: "=IF(F1=2,RAND(),RAND())",
    }
    install = [_add("Data"), _set(now, "=NOW()"), _set(today, "=TODAY()"),
               *[_set(cell, raw) for cell, raw in formulas.items()],
               _set(link, "=Sheet1!D1-C1"),
               _set(probe, "=IF(AND(RAND()>=0,RAND()<1),1,0)")]

    # First change only clock, then only seed, then neither, then rewind both.
    late = _CLOCK + 1
    seed_a, seed_b = 0x123456789ABCDEF, 0x725456789ABCDEF
    batches = []
    for i, (clock, seed) in enumerate([
        (_CLOCK, seed_a), (late, seed_a), (late, seed_b),
        (late + 999, seed_b), (_CLOCK, seed_a),
    ]):
        ops = install if i == 0 else [_set(counter, str(i))]
        direct = rand_value(seed, *a, 0)
        offset = rand_value(seed, *pair, 0) - rand_value(seed, *pair, 1) + direct
        other = rand_value(seed, *cross, 0)
        serial = 45292 + 86399 / 86400 if clock == _CLOCK else 45293
        batch = _batch(ops, [(now, serial), (today, int(serial)), (a, direct),
                             (b, rand_value(seed, *b, 0)), (pair, offset),
                             (cross, other), (link, offset - other), (probe, 1),
                             (branch, rand_value(seed, *branch, 0 if i == 2 else 1))],
                       clock=clock, seed=seed, fallback="volatile")
        oracle_ops = []
        for op in ops:
            cell = (op["sheet_id"], op.get("row"), op.get("col"))
            oracle_ops.append(_set(cell, _surrogate(formulas[cell], cell, seed))
                              if cell in formulas else op)
        if i:
            oracle_ops.extend(_set(cell, _surrogate(raw, cell, seed))
                              for cell, raw in formulas.items())
        batch["oracle_ops"] = oracle_ops
        batches.append(batch)
    return dict(name="injected-clock-and-keyed-random", batches=batches, cells=_grid(2, 3, 7))


def scenarios():
    return [_spill(), _cycles(), _volatile()]
