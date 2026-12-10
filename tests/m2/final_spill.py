"""Attempted geometry, execution errors, and spill ownership at append checkpoints."""

from redteam.spills import _batch, _case, _set


SHAPE = "spill_shape_change"
OVERLAP = "spill_overlap"


def _sentinels():
    return [_set(f"F{i}", f"=SIN({i})") for i in range(1, 6)]


def scenarios():
    for name, test in (("case", '"JAN"="jan"'), ("numeric-text", '"1"+"2"=3')):
        unchanged = [("A1", 1), ("A2", 2), ("A3", None)]
        yield _case(
            "spill-shape-language-" + name,
            _batch([_set("A1", f"=IF({test},SEQUENCE(2),SEQUENCE(3))"), *_sentinels()],
                   unchanged, expected_reasons=[SHAPE], oracle_sines=5),
            _batch([_set("A1", "=SEQUENCE(2)")], unchanged,
                   expected_reasons=[], oracle_sines=5),
            _batch([_set("A1", "=SEQUENCE(3)")], [("A1", 1), ("A2", 2), ("A3", 3)],
                   expected_reasons=[SHAPE], oracle_sines=5),
        )

    # The two desired rectangles are disjoint. A1 reads its own wanted
    # child A2 and C1's live child C2; C1 reads A2. In the next full pass
    # C1 loses C2 and in the following one it gets it back.
    pair = [_set("A1", "=IF(1,SEQUENCE(2,1,C2+A2),0)"),
            _set("C1", "=SEQUENCE(2,1,A2)")]
    live = [("A1", "#CIRC!"), ("A2", None), ("C1", 0), ("C2", 1)]
    yield _case(
        "spill-selected-sequence-empty-oscillator",
        _batch([*pair, *_sentinels()], live, expected_reasons=["cycle", SHAPE], oracle_sines=5),
        _batch([], [("A1", "#CIRC!"), ("A2", None), ("C1", "#CIRC!"), ("C2", None)],
               expected_reasons=["cycle"], oracle_sines=5),
        _batch([], live, expected_reasons=["cycle"], oracle_sines=5),
    )

    # Upstream advances the pair at append AND at the final evaluation.
    # A late fallback starting from after the append is not equivalent,
    # even if all the values immediately before this batch were exact.
    yield _case(
        "spill-late-fallback-misses-append-pass",
        _batch([*pair, _set("E1", "1"), _set("D1", "=SEQUENCE(2,1,1/E1)"), *_sentinels()],
               [*live, ("D1", 1), ("D2", 2)], expected_reasons=["cycle", SHAPE], oracle_sines=5),
        _batch([dict(op="add_sheet", sheet_id=8, name="More"), _set("E1", "0")],
               [*live, ("D1", "#DIV/0!"), ("D2", None)], expected_reasons=["cycle"],
               oracle_sines=10),
    )

    # A start argument error removes the *actual* child, not the attempted
    # rectangle. In the paired history, only the independent cycle write
    # allows a full pass. Both paths must vacate and restore the child.
    for cyclic in (False, True):
        def cycle_edit(i):
            return [_set("E1", f"=IF(FALSE,E1,{i})")] if cyclic else []

        reasons = ["cycle"] if cyclic else []
        yield _case(
            "spill-start-error-" + ("with-cycle-write" if cyclic else "bounded"),
            _batch([_set("D1", "1"), _set("A1", "=SEQUENCE(2,1,1/D1)"),
                    _set("C1", "=A2+1"), *cycle_edit(3), *_sentinels()],
                   [("A1", 1), ("A2", 2), ("C1", 3)],
                   expected_reasons=[*reasons, SHAPE], oracle_sines=5),
            _batch([_set("D1", "0"), *cycle_edit(4)],
                   [("A1", "#DIV/0!"), ("A2", None), ("C1", 1)],
                   expected_reasons=reasons, oracle_sines=5),
            _batch([_set("D1", "2"), *cycle_edit(5)],
                   [("A1", 0.5), ("A2", 1.5), ("C1", 2.5)],
                   expected_reasons=reasons, oracle_sines=5),
        )

    # At append A1 still says SEQUENCE(2). The two following writes
    # coalesce; they must not project the future SEQUENCE(D1) at append.
    yield _case(
        "spill-append-must-not-see-future-formula",
        _batch([_set("A1", "=SEQUENCE(2)"), *_sentinels()],
               [("A1", 1), ("A2", 2)], expected_reasons=[SHAPE], oracle_sines=5),
        _batch([dict(op="add_sheet", sheet_id=44, name="Added"),
                _set("A1", "=SEQUENCE(D1)"), _set("D1", "2")],
               [("A1", 1), ("A2", 2)], expected_reasons=[], oracle_sines=10),
    )

    # In the selected arm B1 reads its own wanted child B2 while A2 owns
    # it. An empty batch can settle the conflict; its two attempted 2-cell
    # rectangles and authored obstructions have not changed.
    yield _case(
        "spill-selected-sequence-pending-owner",
        _batch([_set("B1", "=IF(1,SEQUENCE(2,1,B2+5),7)"),
                _set("A2", "=SEQUENCE(1,2,90)"), *_sentinels()],
               [("B1", "#CIRC!"), ("A2", 90), ("B2", 91)],
               expected_reasons=["cycle", OVERLAP, SHAPE], oracle_sines=5),
        _batch([], [("B1", "#SPILL!"), ("A2", 90), ("B2", 91)],
               expected_reasons=["cycle", OVERLAP], oracle_sines=5),
    )
    # The same syntactic self-read behind a false branch is NOT pending.
    yield _case(
        "spill-unselected-self-read-stays-clean",
        _batch([_set("B1", "=IF(0,SEQUENCE(2,1,B2+5),SEQUENCE(2,1,40))"),
                _set("A2", "=SEQUENCE(1,2,90)"), *_sentinels()],
               [("B1", 40), ("A2", "#SPILL!"), ("B2", 41)],
               expected_reasons=["cycle", OVERLAP, SHAPE], oracle_sines=5),
        _batch([], [("B1", 40), ("A2", "#SPILL!"), ("B2", 41)],
               expected_reasons=[], oracle_sines=5),
    )
