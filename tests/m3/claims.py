"""Scoring for the exact query and its separate, qualified fallback."""

from dataclasses import dataclass


def exact_difference(got, want):
    if not isinstance(got, str):
        return f"exact proof required; query declined: {got.get('declined')!r}"
    if got != want:
        pos = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b),
                   min(len(got), len(want)))
        return f"proof offset {pos}: {got[pos:pos+140]!r} != {want[pos:pos+140]!r}"


@dataclass
class Qualified:
    """A frozen oracle workbook with one unsettled site; other nodes are exact.

    minimum <= confirmed <= maximum, and cover <= confirmed | possible.
    A hand label can require both arms without claiming both actually ran.
    """
    ref: object
    stamps: dict
    site: tuple
    minimum: set
    maximum: set
    cover: set

    def difference(self, got, target):
        if isinstance(got, str):
            return "exact query succeeded; a decline and qualified trace were required"
        if not got.get("declined") or "possible" not in got:
            return f"missing diagnostic or qualified trace: {got}"
        trace = got["possible"]
        if trace["target"] != list(target):
            return f"wrong qualified target: {trace['target']}"
        records = trace["nodes"]
        cells = [tuple(n["cell"]) for n in records]
        if cells != sorted(set(cells)):
            return "qualified nodes not numerically sorted and unique"
        nodes = dict(zip(cells, records, strict=True))
        pending, seen = [tuple(target)], set()
        while pending:
            cell = pending.pop()
            if cell in seen:
                continue
            seen.add(cell)
            if cell not in nodes:
                return f"qualified closure omits {cell}"
            n = nodes[cell]
            raw, value, formula = self.ref.cell(cell)
            stamp = None if formula or cell in self.ref.spills else self.stamps.get(cell)
            if (n["value"], n["formula"], n["last_tx"]) != (value, raw if formula else None, stamp):
                return f"{cell} qualified node differs from committed value, formula or last_tx"
            reads, possible = (list(map(tuple, n[key])) for key in ("reads", "possible_reads"))
            if any(edges != sorted(set(edges)) for edges in (reads, possible)) or set(reads) & set(possible):
                return f"{cell} reads and possible_reads must be sorted, unique and disjoint"
            union = set(reads + possible)
            if cell == self.site:
                if n["certainty"] != "conservative" or not self.minimum <= set(reads) <= self.maximum:
                    return f"{cell} wrong confirmed reads or certainty: {reads}, {n['certainty']}"
                if missing := self.cover - union:
                    return f"{cell} qualified trace omits required read(s) {sorted(missing)}"
            elif n["certainty"] != "exact" or possible or set(reads) != set(self.ref.direct(cell)):
                return f"{cell} wrong reads or certainty for exact node"
            pending.extend(union)
        if seen != set(nodes) or self.site not in seen:
            return "qualified closure contains unreachable nodes or no unsettled site"


@dataclass
class Claim:
    target: tuple
    exact: str | None
    qualified: Qualified

    def difference(self, got):
        if self.exact is not None and isinstance(got, str):
            return exact_difference(got, self.exact)
        return self.qualified.difference(got, self.target)
