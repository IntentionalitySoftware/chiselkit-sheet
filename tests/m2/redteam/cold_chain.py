"""Cold, effectively acyclic formula installs with a syntactic backedge."""

from dynamic import _batch, _set


def cold_chain(n):
    def cell(r):
        return (1, r, 1)

    ops = [_set(cell(r), f"=SIN($B$1)+A{r + 1}+1") for r in range(1, n)]
    ops.append(_set(cell(n), "=SIN($B$1)+IF(FALSE,A1,0)"))
    batch = _batch(ops, [(cell(r), n - r) for r in range(1, n + 1)])
    return dict(name=f"cold-chain-{n}-inactive-backedge", cells=[], batches=[batch])


def scenarios():
    yield cold_chain(65)
