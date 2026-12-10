"""Independent workbook-wide integrity expectations and labeled injections."""

import hashlib
import math
import struct

from lineage import Referee, coordinates, parse


OVERRIDE = "FormulaOverrideDetected"
ORPHAN = "OrphanNumericRow"
CYCLE = "CircularReference"
LAST_ROW = 1_048_576


def _flag(kind, *cells):
    return {"kind": kind, "cells": [list(cell) for cell in sorted(cells)]}


def _ordered(flags):
    return sorted(flags, key=lambda f: (f["kind"], f["cells"]))


def _entries(snapshot):
    return {tuple(cell[:3]): cell[3:] for cell in snapshot["cells"]}


def _literal(entry):
    return entry is not None and entry[0] not in (None, "") and not entry[2]


def _components(graph):
    """Kosaraju on nodes with outgoing reads; iterative even on deep workbooks."""
    edges = {a: [b for b in reads if b in graph] for a, reads in graph.items()}
    reverse = {a: [] for a in edges}
    for a, successors in edges.items():
        for b in successors:
            reverse[b].append(a)
    seen = set()
    order = []
    for root in edges:
        if root in seen:
            continue
        seen.add(root)
        dfs = [(root, iter(edges[root]))]
        while dfs:
            a, it = dfs[-1]
            b = next(it, None)
            if b is None:
                order.append(a)
                dfs.pop()
            elif b not in seen:
                seen.add(b)
                dfs.append((b, iter(edges[b])))
    seen.clear()
    for root in reversed(order):
        if root in seen:
            continue
        members = []
        stack = [root]
        seen.add(root)
        while stack:
            a = stack.pop()
            members.append(a)
            for b in reverse[a]:
                if b not in seen:
                    seen.add(b)
                    stack.append(b)
        if len(members) > 1 or root in edges[root]:
            yield tuple(sorted(members))


def _orphan_rows(entries, graph, sums):
    referenced = {b for reads in graph.values() for b in reads}
    groups = set()
    for ranges in sums.values():
        for (s, top, left), (t, bottom, right) in ranges:
            assert s == t and top <= bottom and left <= right
            for r in (top - 1, bottom + 1):
                if not 1 <= r <= LAST_ROW:
                    continue
                nums = []
                for col in range(left, right + 1):
                    a = (s, r, col)
                    entry = entries.get(a)
                    if _literal(entry) and entry[1][0] == "number":
                        nums.append(a)
                if nums and referenced.isdisjoint(nums):
                    groups.add(tuple(nums))
    return groups


def _template(raw, addr):
    def norm(node):
        if node[0] == "ref":
            _, sheet, token = node
            r, c = coordinates(token)
            ac = token.startswith("$")
            ar = "$" in token.lstrip("$")
            return ("ref", None if sheet is None else sheet.casefold(),
                    ac, c if ac else c - addr[2], ar, r if ar else r - addr[1])
        if node[0] == "bin":
            return ("bin", node[1], norm(node[2]), norm(node[3]))
        if node[0] == "un":
            return ("un", node[1], norm(node[2]))
        if node[0] == "call":
            return ("call", node[1], tuple(map(norm, node[2])))
        return node
    return norm(parse(raw))


def _holes(entries, key):
    result = set()
    for (s, r, c), entry in entries.items():
        if not _literal(entry):
            continue
        for dr, dc in ((1, 0), (0, 1)):
            before, after = (s, r - dr, c - dc), (s, r + dr, c + dc)
            if (before in entries and entries[before][2]
                    and after in entries and entries[after][2]
                    and key(before) == key(after)):
                result.add((s, r, c))
                break
    return result


def expected_flags(scenario, snapshots):
    """One complete sorted report per committed state, using oracle inputs only."""
    previous = {}
    overrides = set()
    reports = []
    for step, snapshot in zip(scenario["steps"], snapshots, strict=True):
        entries = _entries(snapshot)
        overrides = {a for a in overrides if _literal(entries.get(a))}
        for edit in step["cells"]:
            addr = tuple(edit[:3])
            if addr in previous and previous[addr][2] and _literal(entries.get(addr)):
                overrides.add(addr)
        ref = Referee(scenario, snapshot)
        graph = ref.graph()
        holes = _holes(entries, lambda a: _template(entries[a][0], a))
        reports.append(_ordered([
            *(_flag(OVERRIDE, a) for a in overrides | holes),
            *(_flag(ORPHAN, *row) for row in _orphan_rows(entries, graph, ref.sum_ranges)),
            *(_flag(CYCLE, *scc) for scc in _components(graph)),
        ]))
        previous = entries
    return reports


def _step(cells, targets=()):
    return {"cells": list(map(list, cells)), "targets": list(map(list, targets))}


def _scenario(*steps, sheets=((1, "Sheet1"),), names=()):
    return {"sheets": list(map(list, sheets)), "names": list(map(list, names)), "steps": list(steps)}


def _cases():
    a = lambda row, col: (1, row, col)
    s = lambda row, col: (93, row, col)
    sheets = ((1, "Sheet1"), (93, "Ledger"))

    b2, b3, b5, solo = a(2, 2), a(3, 2), a(5, 2), s(9, 6)
    clean = [(1, r, 1, str(r)) for r in range(2, 6)]
    clean += [(1, r, 2, f"=A{r}*2") for r in range(2, 6)]
    clean += [(*s(9, 1), "5"), (*solo, "-A9"), (*a(20, 8), "12")]
    yield "integrity-journal", _scenario(
        _step(clean),
        _step([(*b3, "6"), (*b2, "4"), (*b5, "10"), (*solo, "-5")]),
        _step([(*b3, "60"), (*b2, "=A2*2"), (*b5, ""), (*a(20, 8), "=2"), (*a(20, 8), "12")]),
        _step([]),
        _step([(*b3, "=A3*2"), (*solo, "-A9"), (*b5, "13")]),
        sheets=sheets,
    ), [[], [_flag(OVERRIDE, x) for x in (b2, b3, b5, solo)],
        [_flag(OVERRIDE, x) for x in (b3, solo)], [_flag(OVERRIDE, x) for x in (b3, solo)], []]

    horizontal, vertical = a(6, 4), s(9, 3)
    yield "integrity-copy-templates", _scenario(
        _step([(*a(6, 3), "=C$2+$A6"), (*a(6, 5), "=E$2+$A6"),
               (*s(8, 3), "=A8*$B$1"), (*s(10, 3), "=A10*$B$1"),
               (*a(12, 2), "=A12+1"), (*a(13, 2), "2"), (*a(14, 2), "=A12+1"),
               (*a(18, 2), "=$A18"), (*a(19, 2), "2"), (*a(20, 2), "=A20"),
               (*a(24, 2), '="A24"'), (*a(25, 2), "A25"), (*a(26, 2), '="A26"'),
               (*s(1, 7), "17"), (*s(2, 7), "+A2")]),
        _step([(*horizontal, "0"), (*vertical, "'fixed")]),
        _step([(*horizontal, "=D$2+$A6"), (*vertical, "=A9*$B$1")]),
        sheets=sheets,
    ), [[], [_flag(OVERRIDE, x) for x in (horizontal, vertical)], []]

    high, low = s(3, 2), s(7, 2)
    yield "integrity-orphan-bounds", _scenario(
        _step([(*s(1, 1), "1"), (*s(2, 1), "2"), (*s(4, 2), "2"), (*s(6, 3), "4"),
               (*s(LAST_ROW, 4), "8"), (*s(7, 4), "19"), (*s(3, 3), "'12"),
               (*a(1, 1), "=SUM(Ledger!A1:A2)"), (*a(5, 1), "=SUM(Block)"),
               (*a(6, 1), f"=SUM(Ledger!D{LAST_ROW-1}:D{LAST_ROW})")]),
        _step([(*high, "3"), (*low, "9"), (*s(7, 3), "11"), (*s(3, 1), "6"),
               (*s(LAST_ROW-2, 4), "13")]),
        _step([(*a(9, 1), "=Ledger!B7")]),
        _step([(*high, ""), (*s(3, 1), "TRUE"), (*s(LAST_ROW-2, 4), "")]),
        sheets=sheets, names=(("Block", "Ledger!$B$4:$C$6"),),
    ), [[], [_flag(ORPHAN, *row) for row in
             ((s(3, 1),), (high,), (low, s(7, 3)), (s(LAST_ROW-2, 4),))],
        [_flag(ORPHAN, *row) for row in ((s(3, 1),), (high,), (s(LAST_ROW-2, 4),))], []]

    root, back, self_edge = a(1, 1), s(1, 1), s(5, 3)
    yield "integrity-structural-cycles", _scenario(
        _step([(*root, "=INDIRECT(B1)"), (*a(1, 2), "Ledger!A2"), (*s(2, 1), "17"),
               (*back, "=Sheet1!A1"), (*a(1, 3), "=A1+1"), (*s(1, 4), "=A1"),
               (*a(7, 3), "=#CIRC!"), (*a(7, 4), "=C7"), (*self_edge, "3")]),
        _step([(*a(1, 2), "Ledger!A1"), (*self_edge, "=OFFSET(C5,0,0)")]),
        _step([(*a(1, 2), "Ledger!A2"), (*self_edge, "=A2")]),
        sheets=sheets,
    ), [[], [_flag(CYCLE, root, back), _flag(CYCLE, self_edge)], []]

    p, q, r, t = [a(10, c) for c in range(1, 5)]
    yield "integrity-scc-merge-and-split", _scenario(
        _step([(*p, "=1"), (*q, "=A10+C10"), (*r, "=2"), (*t, "=C10")]),
        _step([(*p, "=B10"), (*r, "=D10")]),
        _step([(*t, "=C10+A10")]),
        _step([(*q, "=C10"), (*t, "=12")]),
    ), [[], [_flag(CYCLE, p, q), _flag(CYCLE, r, t)], [_flag(CYCLE, p, q, r, t)], []]


def integrity_cases():
    for name, scenario, _ in _cases():
        yield name, scenario


def assert_campaign(name, results):
    expected = next(labels for n, _, labels in _cases() if n == name)
    for tx, (actual, wanted) in enumerate(zip(results, expected, strict=True), 1):
        if actual != _ordered(wanted):
            raise AssertionError(f"{name} tx{tx}: expected {_ordered(wanted)}, got {actual}")


def tamper_fixture(fixture, snapshot, seed=0):
    """Return (one injection transaction, exact labeled report for its postimage)."""
    cells = _entries(snapshot)
    salt = f"{seed}:{fixture['sheets']}".encode()
    pivot = int.from_bytes(hashlib.sha256(salt).digest()[:4], "big")
    vertical = [(3, row, 6) for row in (4, 24, 1003, 4 + pivot % 1000)]
    edits, flags = [], []
    for options in (vertical[pivot % 4:] + vertical[:pivot % 4], [(4, 4, 7)]):
        for a in options:
            raw, val, stored = cells[a]
            if stored and val[0] == "number":
                number = struct.unpack(">d", bytes.fromhex(val[1]))[0]
                if math.isfinite(number):
                    edits.append((*a, repr(number)))
                    flags.append(_flag(OVERRIDE, a))
                    break
        else:
            raise AssertionError(f"no numeric formula to replace in {options}")
    orphan, h, i = (3, 1004, 2), (1, 10, 8), (1, 10, 9)
    for a in (orphan, h, i):
        if a in cells:
            raise AssertionError(f"fixture has no reserved clean location at {a}")
    edits.extend([(*orphan, "9137"), (*h, "=I10+1"), (*i, "=H10-1")])
    flags.extend([_flag(ORPHAN, orphan), _flag(CYCLE, h, i)])
    return _step(edits, [edit[:3] for edit in edits]), _ordered(flags)


def assert_silent_tamper(before_snapshot, after_snapshot, flags):
    before, after = _entries(before_snapshot), _entries(after_snapshot)
    for f in flags:
        if f["kind"] != OVERRIDE:
            continue
        a, = map(tuple, f["cells"])
        if not (before[a][2] and _literal(after[a]) and before[a][1] == after[a][1]):
            raise AssertionError(f"{a}: not a same-bit formula-to-literal overwrite")
