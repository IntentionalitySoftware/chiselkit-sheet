"""Oracle-witnessed spill histories for the M2 gate."""

import struct


def _cell(address, sheet_id=1):
    return [sheet_id, int(address[1:]), ord(address[0]) - ord("A") + 1]


def _set(address, raw, sheet_id=1):
    _, row, col = _cell(address, sheet_id)
    return dict(op="set", sheet_id=sheet_id, row=row, col=col, input=raw)


def _value(x):
    if x is None:
        return ["blank"]
    if isinstance(x, str):
        return ["error", x]
    return ["number", struct.pack(">d", x).hex()]


def _batch(ops, witnesses, *, reshape=False, **checks):
    batch = dict(clock_ms=0, seed=0, ops=ops, **checks)
    batch["witness"] = [[*_cell(address), _value(value)] for address, value in witnesses]
    if reshape:
        batch["fallbacks"] = ["spill_shape_change"]
    return batch


def _case(name, *batches):
    return dict(name=name, cells=[], batches=list(batches))


def scenarios():
    yield _case(
        "spill-append-mid-batch-changes-owner",
        _batch([_set("B1", "=SEQUENCE(IFERROR(New!A1+1,2),1,10)"),
                _set("A2", "=SEQUENCE(1,2,20)")],
               [("B1", 10), ("A2", "#SPILL!"), ("B2", 11)], reshape=True),
        # Appending the empty sheet shrinks B1; A2 now owns B2. The final
        # write restores B1's desired size, but cannot displace A2.
        _batch([dict(op="add_sheet", sheet_id=2, name="New"), _set("A1", "1", 2)],
               [("B1", "#SPILL!"), ("A2", 20), ("B2", 21)], reshape=True),
    )
    yield _case(
        "spill-error-element-is-not-a-blocked-array",
        _batch([_set("A2", "42"), _set("A1", "=SEQUENCE(2)")],
               [("A1", "#SPILL!"), ("A2", 42)], reshape=True),
        # B1 successfully spills the *value* #SPILL! followed by 42. Do
        # not probe B2: cell_addresses must enumerate the nonblank child.
        _batch([_set("B1", "=A1:A2"), _set("D2", "=B2+1")],
               [("B1", "#SPILL!"), ("B2", 42), ("D2", 43)], reshape=True),
        _batch([_set("A2", "47")],
               [("A1", "#SPILL!"), ("B2", 47), ("D2", 48)], cone=3),
    )
    yield _case(
        "spill-recover-after-clearing-circular-peer",
        _batch([_set("A1", "=SEQUENCE(2,1,C2+1)")],
               [("A1", 1), ("A2", 2)], reshape=True),
        _batch([_set("C1", "=SEQUENCE(2,1,A2+1)")],
               [("A1", "#CIRC!"), ("A2", None), ("C1", "#CIRC!"), ("C2", None)],
               reshape=True),
        _batch([_set("C1", "")], [("A1", 1), ("A2", 2), ("C1", None)], reshape=True),
    )
    yield _case(
        "spill-competitor-settles-on-next-evaluation",
        _batch([_set("B1", "=SEQUENCE(2,1,B2+5)"), _set("A2", "=SEQUENCE(1,2,90)")],
               [("B1", "#CIRC!"), ("B2", 91), ("A2", 90)], reshape=True),
        # In the next full oracle pass B2 is already occupied by A2. B1
        # is blocked, not self-contradictory, even without a pertinent edit.
        _batch([_set("E5", "8")], [("B1", "#SPILL!"), ("B2", 91), ("A2", 90)],
               reshape=True),
    )
    yield _case(
        "spill-stable-circular-footprint-no-full-restart",
        _batch([_set("D1", "1"), _set("A1", "=SEQUENCE(2,1,IF(D1>0,10,A2+D1))"),
                *[_set(f"F{r}", f"=SIN({r})") for r in range(1, 6)]],
               [("A1", 10), ("A2", 11)], reshape=True),
        _batch([_set("D1", "0")], [("A1", "#CIRC!"), ("A2", None)], reshape=True),
        # Same 2x1 attempted shape, same self-reference, same #CIRC!, same
        # empty child. A restart is not evidence of a changed footprint.
        _batch([_set("D1", "-1")], [("A1", "#CIRC!"), ("A2", None)],
               cone=1, oracle_sines=5),
        _batch([_set("D1", "2")], [("A1", 10), ("A2", 11)], reshape=True),
    )
    yield _case(
        "spill-unchanged-blocked-rewrite-changes-next-fallback",
        _batch([_set("B1", "=SEQUENCE(1,2)"),
                _set("C1", "=SEQUENCE(1+F4)"),
                _set("A2", "=IF(C2=0,SEQUENCE(1,3),0)")],
               [("B1", "#SPILL!"), ("C1", 1), ("A2", "#CIRC!"), ("C2", None)],
               reshape=True),
        _batch([_set("B1", "=SEQUENCE(1,2,C2)")],
               [("B1", "#SPILL!"), ("A2", "#CIRC!"), ("C2", None)]),
        _batch([_set("F4", "1")],
               [("B1", "#SPILL!"), ("A2", "#CIRC!"), ("C2", 2)], reshape=True),
    )
