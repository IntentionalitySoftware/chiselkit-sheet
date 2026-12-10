"""Negative controls for spill eligibility; the actual histories also run upstream."""

from dynamic import _batch, _set


def scenarios():
    b1, a2, b2, d1, e5 = (1, 1, 2), (1, 2, 1), (1, 2, 2), (1, 1, 4), (1, 5, 5)
    yield dict(name="overlap-only-and-unrelated-stable-spill", cells=[], batches=[
        _batch([_set(b1, "=SEQUENCE(2,1,D1+10)"), _set(a2, "=SEQUENCE(1,2,90)")],
               [(b1, 10), (a2, "#SPILL!"), (b2, 11)]),
        _batch([_set(e5, "8")], [(b1, 10), (a2, "#SPILL!"), (b2, 11)], cone=0),
        _batch([_set(d1, "3")], [(b1, 13), (a2, "#SPILL!"), (b2, 14)]),
        _batch([], [(b1, 13), (a2, "#SPILL!"), (b2, 14)], cone=0),
    ])
    for raw, first in (("=1/0", ["error", "#DIV/0!"]), ("invoice", ["text", "invoice"])):
        install = _batch([_set((1, 6, 4), raw), _set((1, 6, 5), "73"),
                          _set(b1, "=SEQUENCE(2,1,B2+5)"), _set(a2, "=D6:E6")],
                         [(b1, "#CIRC!"), (b2, 73)])
        settle = _batch([], [(b1, "#SPILL!"), (b2, 73)])
        for batch in (install, settle):
            batch["witness"].append([*a2, first])
        yield dict(name=f"pending-spill-winner-with-{first[0]}-first-element", cells=[],
                   batches=[install, settle])


def selftest():
    from . import footprints, pending_anchors, spill_policy
    from dynamic import _w

    a1, b1, a2, b2 = (1, 1, 1), (1, 1, 2), (1, 2, 1), (1, 2, 2)
    c1, c2, d1, e5 = (1, 1, 3), (1, 2, 3), (1, 1, 4), (1, 5, 5)
    sheets = [[1, "Sheet1"], [2, "Source"]]
    shape, overlap = "spill_shape_change", "spill_overlap"

    def state(*cells):
        return dict(sheets=sheets, cells=[
            [*p, raw, value if isinstance(value, list) else _w(p, value)[-1]]
            for p, raw, value in cells])

    def check(prior, edits, affected, expected):
        batch = dict(ops=[_set(p, v) for p, v in edits], fallbacks=[shape, overlap, "anything"])
        actual = spill_policy({"batches": [batch]}, 0, prior, object(), set(affected))
        assert actual == expected, (actual, expected, edits)

    plain = state((a1, "1", 1), (b1, "=A1+1", 2))
    check(plain, [(a1, "9")], [a1, b1], set())
    check(plain, [(a1, '="SEQUENCE(2)"')], [a1], set())
    for raw in ("=SEQUENCE(SUM(C1:C2))", "=TRANSPOSE(C1:C2)", "=SEQUENCE(2)+1"):
        try:
            footprints(plain, {"ops": [_set(a1, raw)]})
        except ValueError:
            pass
        else:
            raise AssertionError(f"unsupported shape was silently accepted: {raw}")
    stable = state((a1, "=SEQUENCE(C1,2,D1+1)", 1), (b1, None, 2),
                   (c1, "1", 1), (d1, "0", 0))
    assert footprints(stable) == {a1: {b1}}
    assert footprints(stable, {"ops": [_set(c1, "2")]}) == {a1: {b1, a2, b2}}
    check(stable, [(e5, "1")], [e5], set())
    check(stable, [(d1, "2")], [d1, a1], set())
    check(stable, [(c1, "2")], [c1, a1], {shape})
    check(stable, [(c1, "2"), (c1, "1")], [c1, a1], set())
    check(stable, [(a1, "1")], [a1], {shape})
    check(stable, [(b1, "1")], [b1], {shape})
    conditional = state((a1, "=IF(D1,SEQUENCE(2),0)", 0), (d1, "0", 0))
    check(conditional, [(d1, "1")], [d1, a1], {shape})

    blocked = state((a1, "=SEQUENCE(1,2)", "#SPILL!"), (b1, "2", 2))
    check(blocked, [(b1, "3")], [b1, a1], set())
    check(blocked, [(a1, "=SEQUENCE(1,2,B1)")], [a1], set())
    check(blocked, [(b1, "")], [b1], {shape})
    circular = state((a1, "=SEQUENCE(1,2,B1+D1)", "#CIRC!"), (d1, "1", 1))
    assert not pending_anchors(circular)
    check(circular, [], [], set())

    competing = state((b1, "=SEQUENCE(2,1,D1+10)", 10),
                      (a2, "=SEQUENCE(1,2,90)", "#SPILL!"), (b2, None, 11))
    check(competing, [(e5, "8")], [e5], set())
    check(competing, [(d1, "3")], [b1, d1], {overlap})
    check(competing, [], [], set())
    assert not pending_anchors(competing)
    for first in (["error", "#SPILL!"], ["text", "invoice"]):
        source = (2, 1, 1)
        winner = state((b1, "=SEQUENCE(2,1,B2+5)", "#CIRC!"),
                       (a2, "=Source!A1:B1", first), (b2, None, 73), (source, "raw", first))
        winner["owners"] = [[*b2, *a2[1:]]]
        assert pending_anchors(winner) == {b1, a2}
        check(winner, [], [], {overlap})
        for expr, expected in (("=IF(0,7,IF(1,SEQUENCE(2,1,B2+5),7))", {b1, a2}),
                               ("=IF(0,SEQUENCE(2,1,B2+5),7)", set())):
            winner["cells"][0][3] = expr
            assert pending_anchors(winner) == expected
    error_element = state((a1, "=Source!A1:B1", "#SPILL!"), (b1, None, 42))
    assert footprints(error_element) == {a1: {b1}}
    check(error_element, [((2, 1, 2), "43")], [a1], set())

    peer, child = (2, 1, 3), (2, 2, 3)
    for first, last in ((0, 1), ("#CIRC!", None)):
        oscillator = state((a1, "=SEQUENCE(2,1,Source!C2+A2)", "#CIRC!"),
                           (peer, "=SEQUENCE(2,1,Sheet1!A2)", first), (child, None, last))
        oscillator["owners"] = [[*child, *peer[1:]]] if last is not None else []
        assert pending_anchors(oscillator) == {a1, peer}
        check(oscillator, [], [], set())
    independent = state((a1, "=SEQUENCE(2,1,A2)", "#CIRC!"),
                        (c1, "=SEQUENCE(2,1,C2)", "#CIRC!"))
    assert not pending_anchors(independent)
    check(independent, [], [], set())
