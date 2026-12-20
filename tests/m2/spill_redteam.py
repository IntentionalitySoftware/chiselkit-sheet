"""Oracle-witnessed spill reports across edge geometry, restarts and checkpoints."""

from dynamic import _batch, _set, rand_value


def edge_overwrites():
    anchor, right = (1, 1048575, 16383), (1, 1048575, 16384)
    below, corner = (1, 1048576, 16383), (1, 1048576, 16384)
    height, width, mirror = [(1, 1, c) for c in range(1, 4)]
    raw = "=SEQUENCE(A1,B1)"
    full = [(anchor, 1), (right, 2), (below, 3), (corner, 4), (mirror, 4)]
    outside = [(anchor, "#SPILL!"), (right, None), (below, None), (corner, None), (mirror, 0)]
    return dict(name="spill-corner-overwrite-and-restore", cells=[], batches=[
        _batch([_set(height, "2"), _set(width, "2"), _set(anchor, raw),
                _set(mirror, "=XFD1048576")], full),
        _batch([_set(height, "3")], outside),
        _batch([_set(height, "1"), _set(width, "3")], outside),
        _batch([_set(width, "2"), _set(height, "2")], full),
        # Same numeric value; formerly a child, now an authored formula.
        _batch([_set(corner, "=4")], [(anchor, "#SPILL!"), (right, None),
                                       (below, None), (corner, 4), (mirror, 4)]),
        _batch([_set(height, "1")], [(anchor, 1), (right, 2), (below, None), (corner, 4)]),
        _batch([_set(corner, ""), _set(height, "2")], full),
        # The append sees a scalar and a temporary blocker. Neither belongs
        # in the final diff. Only the two explicitly set addresses are direct.
        _batch([_set(anchor, "1"), _set(corner, "99"),
                dict(op="add_sheet", sheet_id=97, name="Between"),
                _set(anchor, raw), _set(corner, "")], full),
        _batch([_set(anchor, "1")], [(anchor, 1), (right, None), (below, None),
                                     (corner, None), (mirror, 0)]),
    ])


def typed_children():
    a1, b1, a2, b2 = (1, 1, 1), (1, 1, 2), (1, 2, 1), (1, 2, 2)
    e1, f1, e2, f2 = (1, 1, 5), (1, 1, 6), (1, 2, 5), (1, 2, 6)
    empty, text, err = ["text", ""], ["text", "#DIV/0!"], ["error", "#DIV/0!"]
    zero, negzero = ["number", "0000000000000000"], ["number", "8000000000000000"]
    one, blank = ["number", "3ff0000000000000"], ["blank"]
    restored = [empty, text, one, negzero]
    blocked = [["error", "#SPILL!"], blank, blank, empty]

    def batch(ops, values):
        return dict(ops=ops, clock_ms=0, seed=0,
                    witness=[[*cell, v] for cell, v in zip((a1, b1, a2, b2), values, strict=True)])

    return dict(name="spill-typed-children-and-empty-text-blocker", cells=[], batches=[
        batch([_set(a1, "=E1:F2"), _set(e1, '=""'), _set(f1, "=1/0"),
               _set(e2, "TRUE"), _set(f2, "0")], [empty, err, ["boolean", True], zero]),
        batch([_set(f1, "'#DIV/0!"), _set(e2, "1"), _set(f2, "=-0")], restored),
        batch([_set(b2, '=""')], blocked),
        batch([_set(a1, "=E1:F1")], [empty, text, blank, empty]),
        batch([_set(a1, "=E1:F2")], blocked),
        batch([_set(b2, "")], restored),
        batch([_set(a1, "")], [blank, blank, blank, blank]),
    ])


def restarting_entropy():
    a, c, d, f, g, h, i, j, k = [(1, 1, col) for col in (1, 3, 4, 6, 7, 8, 9, 10, 11)]
    a2, d6 = (1, 2, 1), (1, 6, 4)
    midnight = 1_704_153_600_000
    install = [_set(a, "=RANDARRAY(F1,1,0*RAND()+0*SUMSQ(D:D),1)"),
               _set(c, "=SEQUENCE(3,1,10)"), _set(d, "=SEQUENCE(G1)"),
               _set(f, "2"), _set(g, "5"), _set(h, "=NOW()"), _set(i, "=TODAY()"),
               _set(j, "=IFERROR(1/D6,LET(x,RAND(),x))"),
               _set(k, "=LAMBDA(x,RAND()+x)(0)")]
    day_end = 86399 / 86400

    def draws(seed, first):
        return [(a, rand_value(seed, first)), (a2, rand_value(seed, first + 1))]

    def tail(seed, first):
        return [(j, rand_value(seed, first)), (k, rand_value(seed, first + 1))]

    return dict(name="randarray-restart-append-clock-rewind", seeded=True, cells=[], batches=[
        # SUMSQ's whole-column read initially clipped to a smaller used
        # area. D's spill triggers a restart after the first three draws.
        _batch(install, [*draws(0, 4), *tail(0, 6), (h, 45292 + day_end), (i, 45292)],
               clock=midnight - 1),
        _batch([], [*draws(0, 1), *tail(0, 3)], clock=midnight - 1),
        _batch([_set(f, "4"), _set(g, "7"), dict(op="add_sheet", sheet_id=44, name="Mid"),
                _set(f, "3"), dict(op="add_sheet", sheet_id=9, name="Last"),
                _set(f, "2"), _set(g, "4")],
               # Decision A (docs/contracts/m13.md §4.1, draw-position): every evaluation starts from
               # natural order, so this one restarts, and its abandoned passes take draws 12-16
               # first; pristine's live order kept the earlier restarts and drew from 12.
               [*draws(31, 17), *tail(31, 19), (d6, None), (h, 45293), (i, 45293)],
               clock=midnight, seed=31),
        _batch([], [*draws(31, 1), *tail(31, 3)], clock=midnight, seed=31),
        _batch([_set(a2, "17")], [(a, "#SPILL!"), (a2, 17), *tail(31, 3)],
               clock=midnight, seed=31),
        # D6 now exists, so the skipped IFERROR fallback takes no draw.
        # The same: D's spill grows, A restarts, and the visible draws start at 4, not 1.
        _batch([_set(a2, ""), _set(g, "9")], [*draws(31, 4), (d6, 6), (j, 1 / 6),
                                               (k, rand_value(31, 6)), (h, 25569), (i, 25569)],
               clock=-1, seed=31),
        _batch([], [*draws(31, 1), (k, rand_value(31, 3)), (h, 25568 + day_end), (i, 25568)],
               clock=-1001, seed=31),
    ])


def scenarios():
    yield edge_overwrites()
    yield typed_children()
    yield restarting_entropy()
