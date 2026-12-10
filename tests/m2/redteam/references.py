"""Small effective read sets with observable, nonvolatile reference formulas."""

from dynamic import _batch, _set, rand_value


def addr(r, c):
    return (1, r, c)


def reference_cone(label, expr, selector, expected):
    rows = range(1, 4)
    ops = []
    for r in rows:
        ops.extend([
            _set(addr(r, 1), selector.format(r=r)),
            _set(addr(r, 2), str(r)),
            _set(addr(r, 3), str(10 * r)),
            _set(addr(r, 4), "=SIN($Z$1)+" + expr.format(r=r)),
        ])
    witnesses = [(addr(r, 4), expected(r)) for r in rows]

    return dict(name=f"effective-cone-{label}", cells=[], batches=[
        _batch(ops, witnesses),
        _batch([_set(addr(4, 5), "7")], witnesses),
    ])


def indirect_retarget():
    selector, old, new, reader, user, total = [addr(1, c) for c in range(1, 7)]
    return dict(name="retire-and-replace-indirect-edge", cells=[], batches=[
        _batch([_set(selector, "B1"), _set(old, "2"), _set(new, "3"),
                _set(reader, "=INDIRECT(A1)"), _set(user, "=D1+1"), _set(total, "=D1+E1")],
               [(reader, 2), (user, 3), (total, 5)]),
        _batch([_set(selector, "C1")], [(reader, 3), (user, 4), (total, 7)]),
        _batch([_set(old, "9")], [(reader, 3), (user, 4), (total, 7)]),
        _batch([_set(new, "8")], [(reader, 8), (user, 9), (total, 17)]),
    ])


def lambda_sites():
    p = (1, 1, 1)
    raw = "=LAMBDA(x,IF(x,RAND(),RAND()))(B1)"
    batches = []
    for i, (seed, branch) in enumerate([(31, 1), (31, 0), (109, 0)]):
        writes = [_set((1, 1, 2), str(branch))]
        b = _batch(writes + ([_set(p, raw)] if i == 0 else []),
                   [(p, rand_value(seed, 0))], seed=seed)
        batches.append(b)
    return dict(name="authored-rand-sites-in-lambda", seeded=True, cells=[], batches=batches)


def inactive_backedge():
    n = 65
    chain = [_set(addr(r, 1), f"=A{r + 1}+1") for r in range(1, n)]
    chain.append(_set(addr(n, 1), "=IF(FALSE,A1,0)+B1"))
    return dict(name="chain-with-inactive-backedge", cells=[], batches=[
        _batch(chain, [(addr(1, 1), n - 1)]),
        _batch([_set(addr(1, 2), "1")], [(addr(1, 1), n)]),
    ])


def unchanged_spill_restart():
    reader, anchor, child, source = addr(1, 1), addr(2, 2), addr(2, 3), addr(1, 4)
    install = [_set(source, "4"), _set(reader, "=C2"),
               _set(anchor, "=SEQUENCE(1,2,IF(FALSE,A1,D1))")]
    sentinels = [_set(addr(r, 6), f"=SIN(E{r})") for r in range(1, 6)]
    return dict(name="same-footprint-restart", cells=[], batches=[
        _batch(install + sentinels, [(reader, 5), (anchor, 4), (child, 5)]),
        _batch([_set(source, "8")], [(reader, 9), (anchor, 8), (child, 9)]),
    ])


def scenarios():
    yield reference_cone("indirect", "SUM(INDIRECT(A{r}))", "B{r}", lambda r: r)
    yield reference_cone("offset", "SUM(OFFSET(B{r},0,A{r}))", "1", lambda r: 10 * r)
    yield reference_cone("range", "SUM(B{r}:(C{r}))", "0", lambda r: 11 * r)
    yield reference_cone("let-name", "LET(v,B{r},v+1)", "0", lambda r: r + 1)
    yield reference_cone("unresolved-name", "IFERROR(Uninstalled(B{r}),B{r})", "0", lambda r: r)
    yield indirect_retarget()
    yield lambda_sites()
    yield inactive_backedge()
    yield unchanged_spill_restart()
