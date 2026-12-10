"""Independent footprint projection for the M2 fixture language.

Only authored input, sheet identities, prior oracle cells, and the independent
affected set enter the decision. No current oracle cell or work counter enters
it. SEQUENCE's start/step and the contents of a returned range are not sizes.
"""

import math
import struct
from itertools import combinations
from operator import add, eq, ge, gt, le, lt, mul, ne, sub, truediv
import re

from fixture_formula import parse


_OPS = {"=": eq, "<>": ne, ">": gt, "<": lt, ">=": ge, "<=": le,
        "+": add, "-": sub, "*": mul, "/": truediv}
_ERROR = object()
_UNKNOWN = object()
_NONE = frozenset()


def _candidate(node):
    kind, op, *args = node
    if (kind, op) in (("call", "SEQUENCE"), ("binary", ":")):
        return True
    if (kind, op) == ("call", "IF"):
        return any([_candidate(arm) for arm in args[1:]])
    if kind == "call" and op in ("FILTER", "SORT", "SORTBY", "UNIQUE", "TRANSPOSE", "RANDARRAY",
                                  "HSTACK", "VSTACK", "TAKE", "DROP", "CHOOSECOLS", "CHOOSEROWS"):
        raise ValueError(f"unsupported fixture array result: {op}")
    if kind in ("binary", "unary") and any(_candidate(arg) for arg in args):
        raise ValueError(f"unsupported array arithmetic in M2 fixture: {node}")
    if (kind, op) == ("call", "IFERROR") and any(_candidate(arg) for arg in args):
        raise ValueError(f"unsupported IFERROR array result in M2 fixture: {node}")
    return False


def _rectangle(a, b):
    return frozenset((a[0], r, c)
                     for r in range(min(a[1], b[1]), max(a[1], b[1]) + 1)
                     for c in range(min(a[2], b[2]), max(a[2], b[2]) + 1))


class _Book:
    def __init__(self, prior):
        self.names = {name.casefold(): sid for sid, name in prior["sheets"]}
        self.raw = {}
        self.values = {}
        self.anchors = {}
        self.owners = {(s, r, c): (s, ar, ac) for s, r, c, ar, ac in prior.get("owners", [])}
        self.edited = set()
        for s, r, c, raw, value in prior["cells"]:
            p = s, r, c
            if raw:
                self.put(p, raw)
            self.values[p] = value

    def put(self, p, raw):
        if raw:
            self.raw[p] = raw
        else:
            self.raw.pop(p, None)
        if raw.startswith("=") and _candidate(node := parse(raw)):
            self.anchors[p] = node
        else:
            self.anchors.pop(p, None)

    def apply(self, op):
        if op["op"] == "add_sheet":
            self.names[op["name"].casefold()] = op["sheet_id"]
        else:
            p = (op["sheet_id"], op["row"], op["col"])
            self.edited.add(p)
            self.put(p, op["input"])

    def key(self, node, sheet):
        if node[0] != "ref":
            raise ValueError(f"unsupported fixture range endpoint: {node}")
        name, r, c = node[1]
        return self.names.get(name) if name else sheet, r, c

    def endpoints(self, node, sheet):
        a = self.key(node[2], sheet)
        return a, self.key(node[3], a[0])

    def scalar(self, node, sheet, seen=frozenset()):
        kind, op, *args = node
        if kind == "value":
            return op
        if kind == "name":
            return {"TRUE": True, "FALSE": False}.get(op, _UNKNOWN)
        if kind == "unary":
            arg = self.scalar(args[0], sheet, seen)
            if not isinstance(arg, (int, float)):
                return arg if arg in (_ERROR, _UNKNOWN) else _ERROR
            return -arg if op == "-" else arg
        if (kind, op) == ("call", "IF"):
            test = self.scalar(args[0], sheet, seen)
            if test in (_UNKNOWN, _ERROR):
                return test
            return self.scalar(args[1 if test else 2], sheet, seen)
        if (kind, op) == ("call", "IFERROR"):
            value = self.scalar(args[0], sheet, seen)
            return self.scalar(args[1], sheet, seen) if value is _ERROR else value
        if kind == "binary" and op in _OPS:
            x, y = (self.scalar(a, sheet, seen) for a in args)
            if _UNKNOWN in (x, y):
                return _UNKNOWN
            if _ERROR in (x, y):
                return _ERROR
            if op in ("+", "-", "*", "/"):
                # Numeric text in a formula participates in arithmetic, not
                # Python string concatenation/repetition. This fixture subset
                # contains ordinary decimal literals, not locale/currency text.
                nums = []
                for operand in (x, y):
                    if isinstance(operand, str):
                        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", operand):
                            raise ValueError(f"unsupported numeric text in shape expression: {operand!r}")
                        operand = float(operand)
                    nums.append(operand)
                x, y = nums
            elif isinstance(x, str) and isinstance(y, str):
                x, y = x.upper(), y.upper()
            try:
                return _OPS[op](x, y)
            except (ZeroDivisionError, TypeError):
                return _ERROR
        if kind != "ref":
            return _UNKNOWN
        p = self.key(node, sheet)
        if p[0] is None or p in seen:
            return _ERROR
        raw = self.raw.get(p, "")
        if raw.startswith("=") and self.edited:
            # Shape drivers in these fixtures are arithmetic/conditional. Do
            # not silently reuse a stale oracle scalar after a dependency edit.
            return self.scalar(parse(raw), p[0], seen | {p})
        if p in self.edited:
            try:
                return float(raw or 0)
            except ValueError:
                return _ERROR
        val = self.values.get(p, ["blank"])
        if val[0] == "number":
            return struct.unpack(">d", bytes.fromhex(val[1]))[0]
        if val[0] == "boolean":
            return val[1]
        return 0 if val[0] == "blank" else _ERROR

    def dims(self, node, sheet):
        kind, op, *args = node
        if (kind, op) == ("call", "IF"):
            flag = self.scalar(args[0], sheet)
            if flag is _UNKNOWN or (flag is not _ERROR and not isinstance(flag, (int, float))):
                raise ValueError(f"unsupported M2 array condition: {args[0]}")
            return None if flag is _ERROR else self.dims(args[1 if flag else 2], sheet)
        if (kind, op) == ("binary", ":"):
            a, b = self.endpoints(node, sheet)
            if a[0] is not None and a[0] == b[0]:
                return abs(b[1] - a[1]) + 1, abs(b[2] - a[2]) + 1
        if (kind, op) == ("call", "SEQUENCE"):
            numbers = [self.scalar(a, sheet) for a in args[:2]]
            if _UNKNOWN in numbers:
                raise ValueError(f"unsupported M2 SEQUENCE dimension: {args[:2]}")
            if all(isinstance(n, (int, float)) for n in numbers) and 1 <= len(args) <= 4:
                h, w = (list(map(math.floor, numbers)) + [1])[:2]
                if 0 < h <= 1048576 and 0 < w <= 16384 and h * w <= 1000000:
                    return h, w
        return None

    def reads(self, node, sheet):
        kind, op, *args = node
        if (kind, op) == ("binary", ":"):
            a, b = self.endpoints(node, sheet)
            return _rectangle(a, b) if a[0] == b[0] else _NONE
        if kind == "ref":
            return {self.key(node, sheet)}
        if (kind, op) == ("call", "IF"):
            flag = self.scalar(args[0], sheet)
            if flag is _UNKNOWN or (flag is not _ERROR and not isinstance(flag, (int, float))):
                raise ValueError(f"unsupported fixture array branch: {args[0]}")
            args = (args[0],) if flag is _ERROR else (args[0], args[1 if flag else 2])
        if (kind, op) == ("call", "IFERROR"):
            first = self.scalar(args[0], sheet)
            if first is _UNKNOWN and self.reads(args[1], sheet):
                raise ValueError(f"unresolved IFERROR fallback reads in fixture: {node}")
            if first is not _ERROR:
                args = args[:1]
        return _NONE.union(*(self.reads(arg, sheet) for arg in args))

    def areas(self, verify_prior=False):
        result = {}
        for anchor, node in self.anchors.items():
            dims = self.dims(node, anchor[0])
            if dims:
                s, r, c = anchor
                h, w = dims
                if r + h - 1 <= 1048576 and c + w - 1 <= 16384:
                    result[anchor] = _rectangle(anchor, (s, r + h - 1, c + w - 1)) - {anchor}
        if verify_prior:
            children = {p for p, v in self.values.items() if p not in self.raw and v[0] != "blank"}
            if missing := children - _NONE.union(*result.values()):
                raise AssertionError(f"prior oracle children without a projected anchor: {sorted(missing)[:4]}")
            for p, a in self.owners.items():
                if p not in result.get(a, _NONE):
                    raise AssertionError(f"prior oracle child {p} outside projected anchor {a}")
        return result

    def observations(self, areas):
        reads = {a: self.reads(self.anchors[a], a[0]) for a in areas}
        signatures = {
            a: (area, "blocked" if area & self.raw.keys() else
                "self-read" if area & reads[a] else "unobstructed")
            for a, area in areas.items() if area
        }
        return reads, signatures


def footprints(prior, batch=None):
    """Attempted rectangles, excluding the anchor; stable-id workbook keys."""
    book = _Book(prior)
    for op in (batch or {}).get("ops", ()):
        book.apply(op)
    return book.areas(verify_prior=batch is None)


def _pending(book, areas, reads):
    def sequence(anchor):
        node = book.anchors[anchor]
        while node[:2] == ("call", "IF"):
            test = book.scalar(node[2], anchor[0])
            if not isinstance(test, (int, float)):
                return False
            node = node[3 if test else 4]
        return node[:2] == ("call", "SEQUENCE")

    circles = {a for a in areas if book.values.get(a) == ["error", "#CIRC!"]}
    cycle_roots, overlap_roots = set(), set()
    for a, b in combinations(areas, 2):
        if a not in circles and b not in circles:
            continue
        for circ, peer in ((a, b), (b, a)):
            # A successful SEQUENCE never returns an error as its first
            # element. A returned range can, so its anchor value is not proof
            # that the range failed to spill.
            if (circ not in circles or not sequence(circ)
                    or not reads[circ] & areas[circ]):
                continue
            observed = reads[circ] & areas[peer]
            unowned = all(p not in book.owners for p in areas[circ] | areas[peer])
            if (sequence(peer)
                    and (any(book.owners.get(p) == peer for p in observed)
                         or (peer in circles and unowned))
                    and not reads[peer] & areas[peer] and not areas[circ] & areas[peer]
                    and not areas[circ] & book.raw.keys() and not areas[peer] & book.raw.keys()
                    and observed and reads[peer] & areas[circ]):
                cycle_roots.update((circ, peer))
            # A self-reading suppressed anchor now finds its wanted child
            # occupied by an unauthored result of a distinct live array.
            if any(book.owners.get(p) == peer for p in areas[circ] & reads[circ]):
                overlap_roots.update((circ, peer))
    return cycle_roots, overlap_roots


def pending_anchors(prior):
    """Roots of a prior, still-pending spill conflict, even with no writes."""
    book = _Book(prior)
    areas = book.areas(verify_prior=True)
    reads, _ = book.observations(areas)
    cycle, overlap = _pending(book, areas, reads)
    return cycle | overlap


def spill_policy(case, index, prior, current, affected):
    """Return allowed spill reasons. `current` is intentionally never read."""
    batch = case["batches"][index]
    if batch.get("reject"):
        return set()
    book = _Book(prior)
    before = book.areas(verify_prior=True)
    reads, signature = book.observations(before)
    _, pending_overlap = _pending(book, before, reads)
    touched = set(affected) | pending_overlap
    reasons = {"spill_overlap"} if pending_overlap else set()

    def checkpoint(areas, signatures, new_sheet=None):
        new_areas = book.areas()
        new_reads, new_signatures = book.observations(new_areas)
        anchors = areas.keys() | new_areas.keys()
        reached = touched | {a for a in anchors if
                             (areas.get(a, _NONE) | new_areas.get(a, _NONE)) & touched}
        if new_sheet is not None:
            reached.update(a for a in new_areas if any(p[0] == new_sheet for p in new_reads[a]))
        if any(a in reached and signatures.get(a) != new_signatures.get(a) for a in anchors):
            reasons.add("spill_shape_change")
        for snapshot in (areas, new_areas):
            for a, b in combinations(snapshot, 2):
                if (a in reached or b in reached) and (
                        b in snapshot[a] or a in snapshot[b] or snapshot[a] & snapshot[b]):
                    reasons.add("spill_overlap")
        return new_areas, new_signatures

    for op in batch["ops"]:
        book.apply(op)
        if op["op"] == "set":
            touched.add((op["sheet_id"], op["row"], op["col"]))
        else:
            before, signature = checkpoint(before, signature, op["sheet_id"])
    checkpoint(before, signature)
    return reasons
