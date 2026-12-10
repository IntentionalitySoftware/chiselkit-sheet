"""Deterministic ordinary (nonvolatile, nonspilling) workbook histories."""

from collections import defaultdict, deque
import random


class _Book:
    def __init__(self, rng, name, names):
        self.rng = rng
        self.name = name
        self.names = names
        self.batches = []
        self.ops = [
            {"op": "add_sheet", "sheet_id": s, "name": n}
            for s, n in enumerate(names[1:], 2)
        ]
        self.cells = set()
        self.formulas = {}
        self.users = defaultdict(set)
        self.writes = set()

    def put(self, p, raw, deps=()):
        s, r, c = p
        self.ops.append({"op": "set", "sheet_id": s, "row": r, "col": c, "input": raw})
        self.writes.add(p)
        self.cells.add(p)
        for q in self.formulas.pop(p, ()):
            self.users[q].remove(p)
        if raw.startswith("="):
            self.formulas[p] = set(deps)
            for q in self.formulas[p]:
                self.cells.add(q)
                self.users[q].add(p)
        else:
            assert not deps

    def batch(self):
        seen = set(self.writes)
        todo = deque(seen)
        while todo:
            for user in self.users.get(todo.popleft(), ()):
                if user not in seen:
                    seen.add(user)
                    todo.append(user)
        self.batches.append({
            "ops": self.ops,
            "cone": sum(p in self.formulas for p in seen),
            "clock_ms": 1_700_000_000_000 + len(self.batches) * 500,
            "seed": self.rng.getrandbits(32),
        })
        self.writes.clear()
        self.ops = []

    def scenario(self):
        assert not self.ops
        return {"name": self.name, "batches": self.batches,
                "cells": [list(p) for p in sorted(self.cells)]}

    def ref(self, src, dst):
        s, r, c = src
        # All graph layouts stay in columns A:Z.
        cell = f"{chr(64 + c)}{r}"
        return cell if s == dst[0] else f"'{self.names[s - 1]}'!{cell}"

    def link(self, dst, src, expr="{}+1"):
        self.put(dst, "=" + expr.format(self.ref(src, dst)), [src])

    def pair(self, dst, a, b, expr="{}+{}"):
        self.put(dst, "=" + expr.format(self.ref(a, dst), self.ref(b, dst)), [a, b])

    def rectangle(self, dst, a, b):
        s, r, c = a
        t, x, y = b
        assert s == t and r <= x and c <= y
        deps = [(s, i, j) for i in range(r, x + 1) for j in range(c, y + 1)]
        self.put(dst, f"=SUM({self.ref(a, dst)}:{self.ref(b, a)})", deps)


def _small(case, rng):
    names = ["Sheet1", "Raw data", "North", "Margin"][:rng.randint(2, 4)]
    book = _Book(rng, f"dag-small-{case}", names)
    sheets = range(1, len(names) + 1)
    depth = rng.randint(4, 9)
    for s in sheets:
        for r in range(1, depth + 4):
            for c in range(1, 5):
                book.cells.add((s, r, c))
    roots = [(s, r, c) for s in sheets for r in (1, 2) for c in (1, 2, 3)]
    for p in roots:
        if rng.randrange(5):
            book.put(p, str(rng.randint(-9, 9)))

    # A two-sheet diamond, an overlapping range, and an unchanged-valued formula.
    x, y = (1, 1, 1), (2, 2, 1)
    left, right, zero = (1, 3, 1), (2, 3, 1), (1, 3, 2)
    join = (2, 4, 1)
    book.put(x, "4")
    book.put(y, "2")
    book.rectangle(left, x, (1, 2, 2))
    book.rectangle(right, x, (1, 1, 3))
    book.link(zero, left, "{}*0")
    book.pair(join, left, right)
    prior = roots + [left, right, zero, join]
    for row in range(5, depth + 3):
        layer = []
        for s in sheets:
            for c in range(1, rng.randint(2, 4) + 1):
                dst = (s, row, c)
                kind = rng.randrange(4)
                if kind == 0:
                    t = rng.choice(sheets)
                    first = rng.randint(1, row - 2)
                    col = rng.randint(1, 3)
                    book.rectangle(dst, (t, first, col), (t, first + 1, col + 1))
                elif kind == 1:
                    book.link(dst, rng.choice(prior), rng.choice(("{}*2", "{}-3", "{}=0")))
                else:
                    book.pair(dst, rng.choice(prior), rng.choice(prior),
                              rng.choice(("{}+{}", "{}-{}", "MAX({},{})")))
                layer.append(dst)
        prior.extend(layer)
    book.batch()
    book.put(x, "10")
    book.put(x, "6")
    book.put(y, "2")
    book.batch()
    book.put(x, "6")
    book.batch()
    book.put(x, "=1/0")
    book.batch()
    book.put(x, "7")
    book.link(left, y)  # Rewire without retaining any of left's old range edges.
    book.batch()
    book.put(x, "8")
    book.batch()
    book.put(y, "30")
    book.batch()
    book.link(left, y, "1 + {}")  # Different raw formula, same value and precedents.
    book.batch()
    book.put(left, "31")
    book.batch()
    book.put(y, "4")
    book.batch()
    for _ in range(rng.randint(3, 7)):
        for _ in range(rng.randint(1, 4)):
            q = rng.choice(roots)
            if rng.randrange(2):
                book.put(q, rng.choice(("", "'=1+1", "'#DIV/0!", "TRUE", "=-2", "=1/0", "π")))
            else:
                dst = rng.choice(layer)
                book.link(dst, q, rng.choice(("{}+1", "LEN({})", "{}=0")))
        book.batch()
    return book.scenario()


def _large(rng, ladder):
    topology = "ladder" if ladder else "diamonds"
    book = _Book(rng, f"dag-large-{topology}", ["Sheet1", "Line items", "Output"])
    n = 1001
    for r in range(1, n + 1):
        a, b = (1, r, 1), (1, r, 2)
        book.put(a, str(rng.randint(1, 24)))
        book.put(b, str(rng.randint(1, 24)))
        if ladder:
            # Ten hops per row, weaving through all three sheets. Each also
            # uses the second root, so many paths can reach the same formula.
            prev = a
            for i in range(10):
                dst = (1 + i % 3, r, 3 + i // 3)
                book.pair(dst, prev, b)
                prev = dst
        else:
            # Two partly overlapping ranges, one including an unwritten cell.
            c, d, e = ((1, r, j) for j in (3, 4, 5))
            f, g, h, k = ((2, r, j) for j in (1, 2, 3, 4))
            m, u, v = ((3, r, j) for j in (1, 2, 3))
            book.pair(c, a, b)
            book.link(d, c, "{}*2")
            book.rectangle(e, b, d)
            book.link(f, a)
            book.rectangle(g, c, (1, r, 6))
            book.pair(h, f, g)
            book.rectangle(k, f, h)
            book.pair(m, k, e)
            book.link(u, m, "{}*0")
            book.pair(v, u, h)
    book.batch()
    rows = rng.sample(range(1, n + 1), 3)
    a, b = (1, rows[0], 1), (1, rows[0], 2)
    pivot, donor = (1, rows[0], 3), (1, rows[1], 1)
    book.put(a, "99")
    book.put(b, "-2")
    book.put(a, "100")
    book.batch()
    book.link(pivot, donor)  # Connect previously disconnected row components.
    book.batch()
    book.put(a, "101")
    book.batch()
    book.put(donor, "=1/0")
    book.batch()
    book.put(donor, "77")
    book.put(pivot, "78")
    book.batch()
    book.put(donor, "77")
    book.batch()
    p = (1, rows[2], 2 if ladder else 6)
    book.put(p, "37")
    book.batch()
    return book.scenario()


def scenarios(cases, seed):
    """A seed determines both the random DAG histories and the large probes."""
    rng = random.Random(seed)
    big = random.Random(rng.getrandbits(64))
    for case in range(cases):
        yield _small(case, random.Random(rng.getrandbits(64)))
    for ladder in (False, True):
        yield _large(random.Random(big.getrandbits(64)), ladder)
