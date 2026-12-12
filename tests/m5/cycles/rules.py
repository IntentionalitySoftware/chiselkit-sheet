"""Independent value membership; unmodified M3 supplies static integrity truth."""

import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "m3"))
from gate import build as build_stock, run as run_stock
from integrity import _components
from lineage import coordinates, parse
from static_graph import static_graph

CIRC = ["error", "#CIRC!"]
SENTINEL = (4294967294, 1, 1)
SHEET = (1, "Sheet1")
CLOCK = 1700000000000


def num(n):
    return ["number", struct.pack(">d", n).hex()]


def addr(a1, sid=1):
    return (sid, *coordinates(a1))


def op(a, raw):
    return dict(op="set", sheet_id=a[0], row=a[1], col=a[2], input=raw)


def batch(ops, seed=0):
    return dict(ops=ops, seed=seed, clock_ms=CLOCK)


def scenario(sheets, names, writes):
    return dict(sheets=sheets, names=names, steps=[dict(
        cells=[[*a, raw] for a, raw in writes.items()], targets=[])])


def snapshot(stock, sheets, names, writes):
    s = scenario(sheets, names, writes)
    row, = run_stock(stock, s)
    return s, row


def dynamic_members(writes, sheets, pinned, *, reverse=False):
    """Trace the executed scalar reads of the dynamic corpus, not all possible destinations."""
    sheet_ids = {name: sid for sid, name in sheets}
    error = object()
    stack, memo, discovered = [], {}, set()

    def address(node, owner):
        assert node[0] == "ref", node
        return addr(node[2], owner if node[1] is None else sheet_ids[node[1]])

    def reference(node, sid):
        if node[0] == "ref":
            return address(node, sid), address(node, sid)
        if node[:2] == ("bin", ":"):
            left, right = node[2:]
            lo = address(left, sid)
            hi = address(right, lo[0])
            return lo, hi
        if node[:2] == ("call", "INDIRECT"):
            text = execute(node[2][0], sid)
            if text is error:
                raise ValueError("unsupported error-valued dynamic address selector in cycle corpus")
            return reference(parse(text), sid)
        if node[:2] == ("call", "OFFSET"):
            base, *parts = node[2]
            tab, row, col = address(base, sid)
            dr, dc, *shape = [int(execute(arg, sid)) for arg in parts]
            height, width = shape or [1, 1]
            return (tab, row + dr, col + dc), (tab, row + dr + height - 1, col + dc + width - 1)
        raise ValueError(f"unsupported reference: {node}")

    def area(node, sid):
        (tab, r, c), (tab2, r2, c2) = reference(node, sid)
        assert tab == tab2
        return [(tab, row, col) for row in range(r, r2 + 1) for col in range(c, c2 + 1)]

    def read(a):
        if a in pinned or a in discovered:
            return error
        if a in memo:
            return memo[a]
        if a in stack:
            discovered.update(stack[stack.index(a):])
            return error
        raw = writes.get(a, "")
        if not raw.startswith("="):
            try:
                return float(raw or 0)
            except ValueError:
                return raw
        stack.append(a)
        value = execute(parse(raw), a[0])
        assert stack.pop() == a
        memo[a] = error if a in discovered else value
        return memo[a]

    def execute(node, sid):
        kind = node[0]
        if kind == "lit":
            return error if node[1] == "error" else node[2]
        if kind == "ref":
            return read(address(node, sid))
        if node[:2] == ("un", "-"):
            value = execute(node[2], sid)
            return error if value is error else -value
        if kind == "bin":
            _, operator, l, r = node
            left = execute(l, sid)
            if left is error:
                return error
            right = execute(r, sid)
            if right is error:
                return error
            if operator == "+":
                return left + right
            if operator == "&":
                return left + right
        if kind == "call":
            _, f, args = node
            first = lambda: execute(args[0], sid)
            if f == "IF":
                cond = first()
                return error if cond is error else execute(args[1 if cond else 2], sid)
            if f == "CHOOSE":
                return execute(args[int(first())], sid)
            if f == "IFERROR":
                x = first()
                return execute(args[1], sid) if x is error else x
            if f == "ISERROR":
                return first() is error
            if f == "SUM":
                total = 0.
                for arg in args:
                    reads = (arg[0] == "ref" or arg[:2] in (("bin", ":"), ("call", "INDIRECT"),
                                                            ("call", "OFFSET")))
                    values = (read(a) for a in area(arg, sid)) if reads else [execute(arg, sid)]
                    for x in values:
                        if x is error:
                            return error
                        if isinstance(x, (float, int)):
                            total += x
                return total
            if f == "ROW":
                return float(reference(args[0], sid)[0][1])
            if f in ("INDIRECT", "OFFSET"):
                cells = area(node, sid)
                assert len(cells) == 1, "only explicit SUM consumes areas in this trace grammar"
                return read(cells[0])
        raise ValueError(f"unsupported executed expression: {node}")

    for key in sorted(writes, reverse=reverse):
        read(key)
    return discovered


def freeze(stock, sheets, names, writes, *, dynamic=False, labels=None, parse_errors=None,
           reverse_members=None):
    original, parsed = snapshot(stock, sheets, names, writes)
    if parse_errors is not None:
        assert set(map(tuple, parsed["parse_errors"])) == set(parse_errors)
    else:
        assert not parsed["parse_errors"], parsed["parse_errors"]
    if labels is None:
        graph, _ = static_graph(original, parsed)
        static = sorted(_components(graph))
    else:
        # CHIS-33 hand-ruled syntax beyond the M3 Python parser's grammar
        # (whole columns, geometric intersection, spill postfix, named LAMBDA).
        static = sorted(tuple(sorted(map(tuple, group))) for group in labels)
    pinned = {a for group in static for a in group}
    runtime = dynamic_members(writes, sheets, pinned) if dynamic else set()
    if dynamic:
        reverse = dynamic_members(writes, sheets, pinned, reverse=True)
        assert reverse == (runtime if reverse_members is None else reverse_members)
    cut = {**writes, **{a: "=M5Sentinel!$A$1" for a in pinned | runtime}, SENTINEL: "=A1"}
    _, isolated = snapshot(stock, [*sheets, (SENTINEL[0], "M5Sentinel")], names, cut)
    values = {tuple(c[:3]): c[4] for c in isolated["cells"]}
    assert values.pop(SENTINEL) == CIRC
    assert all(values[a] == CIRC for a in pinned | runtime)
    return values, static, runtime


MASK = (1 << 64) - 1
GAMMA = 0x9E3779B97F4A7C15


def mix(x):
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & MASK
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & MASK
    return x ^ (x >> 31)


def draw(seed, tx, a, k):
    s = seed
    for component in (tx, *a):
        s = mix((s + GAMMA + component) & MASK)
    return (mix((s + k * GAMMA) & MASK) >> 11) * 2**-53
