"""Spill ownership and nonnumeric first-element regression histories."""

from dynamic import _batch, _set


def scenarios():
    b1, a2, b2, d1, e5 = (1, 1, 2), (1, 2, 1), (1, 2, 2), (1, 1, 4), (1, 5, 5)
    yield dict(name="overlap-only-and-unrelated-stable-spill", cells=[], batches=[
        _batch([_set(b1, "=SEQUENCE(2,1,D1+10)"), _set(a2, "=SEQUENCE(1,2,90)")],
               [(b1, 10), (a2, "#SPILL!"), (b2, 11)]),
        _batch([_set(e5, "8")], [(b1, 10), (a2, "#SPILL!"), (b2, 11)]),
        _batch([_set(d1, "3")], [(b1, 13), (a2, "#SPILL!"), (b2, 14)]),
        _batch([], [(b1, 13), (a2, "#SPILL!"), (b2, 14)]),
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
