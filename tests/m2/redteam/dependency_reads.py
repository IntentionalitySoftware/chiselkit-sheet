"""Reads that aren't ordinary rectangle literals in the stored formula tree."""

from dynamic import _add, _batch, _set, _surrogate, rand_value


def scenarios():
    yield from changing_cycle_entry()
    anchor, peer, child = (1, 1, 1), (2, 1, 3), (2, 2, 3)
    batches = [_batch([_add("Data"), _set(anchor, "=SEQUENCE(2,1,Data!C2+A2)"),
                       _set(peer, "=SEQUENCE(2,1,Sheet1!A2)")],
                      [(anchor, "#CIRC!"), (peer, 0), (child, 1)],
                      fallback="spill_shape_change")]
    for turn in range(1, 8):
        # No writes. Full upstream passes alternate ownership of Data!C2.
        batches.append(_batch([], [(peer, "#CIRC!" if turn % 2 else 0),
                                   (child, None if turn % 2 else 1)],
                              fallback="spill_shape_change"))
    yield dict(name="cross-sheet-spill-cycle-on-empty-batches", cells=[], batches=batches)
    out = (1, 1, 1)
    yield dict(name="info-numfile-observes-append", cells=[], batches=[
        _batch([_set(out, '=INFO("numfile")')], [(out, 1)]),
        _batch([_add("Sales")], [(out, 2)]),
    ])

    # IronCalc walks the sum range and offsets the criteria address in parallel.
    # B2 is read despite the criterion argument spelling only B1.
    total = (1, 1, 3)
    yield dict(name="sumifs-offset-criteria-read", cells=[], batches=[
        _batch([_set((1, 2, 1), "7"), _set(total, "=SUMIFS(A1:A2,B1,1)")], [(total, 0)]),
        _batch([_set((1, 2, 2), "1")], [(total, 7)]),
    ])

    # E1 reaches the observer only. Its other input's cycle has no path
    # back from the observer, and the entry point stays B1 on both passes.
    formulas = ["ISERROR(B1)+E1", "C1", "D1", "B1"]
    install = [_set((1, 1, c), "=SIN($F$1)+" + tail)
               for c, tail in enumerate(formulas, 1)]
    yield dict(name="unchanged-upstream-cycle-outside-cone", cells=[], batches=[
        _batch(install, [(out, 1)]),
        dict(_batch([_set((1, 1, 5), "1")], [(out, 2)], cone=1), oracle_sines=4),
    ])

    raw, seed = "=LET(x,RAND(),x)", 31
    authored = _batch([_set(out, raw)], [(out, rand_value(seed, *out, 0))],
                      seed=seed, fallback="volatile")
    authored["oracle_ops"] = [_set(out, _surrogate(raw, out, seed))]
    yield dict(name="authored-rand-site-in-let", cells=[], batches=[authored])


def changing_cycle_entry():
    switch = (1, 1, 5)
    for name, entry, before, after, marker, link, create in (
        ("retarget-indirect-into-cycle", "=INDIRECT(E1)", "F1", "D1",
         (1, 1, 3), "C1", []),
        ("activate-cross-sheet-cycle-reader", "=IF(E1,D1,0)", "0", "1",
         (2, 1, 1), "Data!A1", [_add("Data")]),
    ):
        mark_formula = "=ISERROR(B1)" if marker[0] == 1 else "=ISERROR(Sheet1!B1)"
        batches = [
            _batch([*create, _set((1, 1, 1), entry), _set((1, 1, 2), "=D1"),
                    _set(marker, mark_formula), _set((1, 1, 4), "=B1+" + link),
                    _set(switch, before)], [(marker, "#CIRC!")]),
            _batch([_set(switch, after)], []),
            _batch([_set(switch, before)], [(marker, "#CIRC!")]),
        ]
        batches[1]["witness"] = [[*marker, ["boolean", True]]]
        yield dict(name=name, cells=[], batches=batches)
        if entry == "=INDIRECT(E1)":
            install = dict(batches[0], ops=[*batches[0]["ops"][:-1], _set(switch, after)],
                           witness=batches[1]["witness"])
            yield dict(name="retarget-indirect-out-of-cycle", cells=[], batches=[install, batches[2]])
