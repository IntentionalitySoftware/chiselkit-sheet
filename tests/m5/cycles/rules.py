"""Independent executed-read membership; unmodified M3 supplies static integrity truth."""

import struct
import sys
import threading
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


class Unsupported(ValueError):
    """Syntax outside the walker's grammar; the fixture must hand-rule its executed pins."""


BLANK = object()
ERROR = object()
METADATA_INFO = {"COL", "ROW", "ADDRESS"}
VALUE_INFO = {"CONTENTS", "TYPE"}


def deep(fn, *args, **kwargs):
    """Run a recursive referee step on a large private stack (logical depth, not the host's)."""
    out = {}

    def target():
        try:
            out["value"] = fn(*args, **kwargs)
        except BaseException as exc:  # re-raised on the caller's thread
            out["error"] = exc

    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, 400_000))
    previous = threading.stack_size(1 << 30)
    try:
        worker = threading.Thread(target=target)
        worker.start()
        worker.join()
    finally:
        threading.stack_size(previous)
        sys.setrecursionlimit(limit)
    if "error" in out:
        raise out["error"]
    return out["value"]


def executed_members(writes, sheets, *, invalid=(), reverse=False):
    """Pins of the executed-loop rule (M9 §7): follow only the value reads that actually happen.

    Roots are demand-evaluated in stable (sheet_id,row,col) order with IronCalc's
    evaluated arguments and lazy arms. A value read that re-enters an active formula
    pins the active segment from that formula through the reader. Static mentions,
    untaken arms and metadata reads (ROW, COLUMN, ISREF, FORMULATEXT, CELL info,
    OFFSET/LET reference bases) never pin. Errors are one class here: the walker only
    needs error-ness and the control values that pick arms and destinations.
    """
    sheet_ids = {name.upper(): sid for sid, name in sheets}
    invalid = set(invalid)
    stack, memo, discovered = [], {}, set()
    authored = sorted(writes)

    def address(node, owner):
        assert node[0] == "ref", node
        if node[1] is None:
            return addr(node[2], owner)
        if node[1].upper() not in sheet_ids:
            raise Unsupported(f"unknown sheet in {node}")
        return addr(node[2], sheet_ids[node[1].upper()])

    def is_reference(node, env):
        return (node[0] == "ref" or node[:2] == ("bin", ":")
                or node[:2] in (("call", "INDIRECT"), ("call", "OFFSET"))
                or (node[0] == "name" and env.get(node[1], ("val",))[0] == "ref"))

    def reference(node, sid, env):
        """Resolve a reference without reading its value (only selector arguments are read)."""
        if node[0] == "ref":
            a = address(node, sid)
            return a, a
        if node[0] == "name" and node[1] in env and env[node[1]][0] == "ref":
            return env[node[1]][1]
        if node[:2] == ("bin", ":"):
            left, right = node[2:]
            if left[0] != "ref" or right[0] != "ref":
                raise Unsupported(f"unsupported range: {node}")
            lo = address(left, sid)
            hi = address(right, lo[0] if right[1] is None else sid)
            if lo[0] != hi[0]:
                raise Unsupported(f"3-D range: {node}")
            return ((lo[0], min(lo[1], hi[1]), min(lo[2], hi[2])),
                    (lo[0], max(lo[1], hi[1]), max(lo[2], hi[2])))
        if node[:2] == ("call", "INDIRECT"):
            text = execute(node[2][0], sid, env)
            if not isinstance(text, str):
                raise Unsupported("non-text dynamic address selector in cycle corpus")
            try:
                target = parse(text)
            except ValueError as exc:
                raise Unsupported(str(exc)) from exc
            return reference(target, sid, {})
        if node[:2] == ("call", "OFFSET"):
            base, *parts = node[2]
            (tab, row, col), _ = reference(base, sid, env)
            values = [execute(arg, sid, env) for arg in parts]
            if any(v is ERROR for v in values):
                raise Unsupported("error-valued OFFSET selector in cycle corpus")
            dr, dc, *shape = [int(number(v)) for v in values]
            height, width = shape or [1, 1]
            return (tab, row + dr, col + dc), (tab, row + dr + height - 1, col + dc + width - 1)
        raise Unsupported(f"unsupported reference: {node}")

    def area(node, sid, env):
        (tab, r, c), (_, r2, c2) = reference(node, sid, env)
        # Blanks hold no formula, so reading them cannot close a loop; keep row-major order.
        return [a for a in authored if a[0] == tab and r <= a[1] <= r2 and c <= a[2] <= c2]

    def read(a):
        if a in discovered:
            return ERROR
        if a in memo:
            return memo[a]
        if a in stack:
            discovered.update(stack[stack.index(a):])
            return ERROR
        raw = writes.get(a, "")
        if a in invalid:
            return ERROR
        if not raw.startswith("="):
            if raw == "":
                return BLANK
            if raw.upper() in ("TRUE", "FALSE"):
                return raw.upper() == "TRUE"
            try:
                return float(raw)
            except ValueError:
                return raw
        try:
            tree = parse(raw)
        except ValueError as exc:
            raise Unsupported(str(exc)) from exc
        stack.append(a)
        value = execute(tree, a[0], {})
        assert stack.pop() == a
        memo[a] = ERROR if a in discovered else value
        return memo[a]

    def number(v):
        if v is ERROR:
            return ERROR
        if v is BLANK:
            return 0.0
        if isinstance(v, bool):
            return float(v)
        if isinstance(v, float):
            return v
        try:
            return float(v)
        except ValueError:
            return ERROR

    def boolean(v):
        if v is ERROR:
            return ERROR
        if v is BLANK:
            return False
        if isinstance(v, (bool, float)):
            return bool(v)
        if v.upper() in ("TRUE", "FALSE"):
            return v.upper() == "TRUE"
        return ERROR

    def rank(v):
        if v is BLANK:
            return (0, 0.0)
        if isinstance(v, bool):
            return (2, v)
        if isinstance(v, float):
            return (0, v)
        return (1, v.upper())

    def compare(op, left, right):
        if left is BLANK and isinstance(right, str):
            left = ""
        if right is BLANK and isinstance(left, str):
            right = ""
        a, b = rank(left), rank(right)
        return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]

    def values_of(arg, sid, env):
        """IronCalc's range/reference arguments: read every cell in order, stop at an error."""
        if is_reference(arg, env):
            for a in area(arg, sid, env):
                v = read(a)
                yield v
                if v is ERROR:
                    return
        else:
            yield execute(arg, sid, env)

    def aggregate(args, sid, env, pick):
        acc = None
        for arg in args:
            direct = not is_reference(arg, env)
            for v in values_of(arg, sid, env):
                if v is ERROR:
                    return ERROR
                if direct:
                    v = number(v)
                    if v is ERROR:
                        return ERROR
                if isinstance(v, float) and not isinstance(v, bool):
                    acc = v if acc is None else pick(acc, v)
        return 0.0 if acc is None else acc

    def execute(node, sid, env):
        kind = node[0]
        if kind == "lit":
            return ERROR if node[1] == "error" else node[2]
        if kind == "ref":
            return read(address(node, sid))
        if kind == "name":
            if node[1] not in env:
                raise Unsupported(f"defined name {node[1]}")
            binding = env[node[1]]
            if binding[0] == "val":
                return binding[1]
            (lo, hi) = binding[1]
            if lo != hi:
                raise Unsupported("multi-cell LET binding used as a value")
            return read(lo)
        if kind == "un":
            value = number(execute(node[2], sid, env))
            return value if value is ERROR or node[1] == "+" else -value
        if kind == "bin":
            _, op, l, r = node
            if op == ":":
                raise Unsupported("bare range used as a value")
            left = execute(l, sid, env)
            right = execute(r, sid, env)
            if left is ERROR or right is ERROR:
                return ERROR
            if op == "&":
                return "".join("" if v is BLANK else str(v) for v in (left, right))
            if op in ("=", "<>", "<", ">", "<=", ">="):
                return compare(op, left, right)
            x, y = number(left), number(right)
            if x is ERROR or y is ERROR:
                return ERROR
            if op == "/" and y == 0:
                return ERROR
            if op == "+":
                return x + y
            if op == "-":
                return x - y
            if op == "*":
                return x * y
            if op == "/":
                return x / y
            raise Unsupported(f"operator {op}")
        if kind != "call":
            raise Unsupported(f"unsupported node: {node}")
        _, f, args = node
        if f == "IF":
            cond = boolean(execute(args[0], sid, env))
            if cond is ERROR:
                return ERROR
            if cond:
                return execute(args[1], sid, env)
            return execute(args[2], sid, env) if len(args) == 3 else False
        if f == "IFS":
            for test, value in zip(args[::2], args[1::2], strict=True):
                cond = boolean(execute(test, sid, env))
                if cond is ERROR:
                    return ERROR
                if cond:
                    return execute(value, sid, env)
            return ERROR
        if f == "SWITCH":
            subject = execute(args[0], sid, env)
            if subject is ERROR:
                return ERROR
            pairs = args[1:]
            for case, value in zip(pairs[::2], pairs[1::2]):
                label = execute(case, sid, env)
                if label is ERROR:
                    return ERROR
                if compare("=", subject, label):
                    return execute(value, sid, env)
            return execute(pairs[-1], sid, env) if len(pairs) % 2 else ERROR
        if f == "CHOOSE":
            index = number(execute(args[0], sid, env))
            if index is ERROR or not 1 <= int(index) < len(args):
                return ERROR
            return execute(args[int(index)], sid, env)
        if f == "IFERROR":
            value = execute(args[0], sid, env)
            return execute(args[1], sid, env) if value is ERROR else value
        if f == "ISERROR":
            return execute(args[0], sid, env) is ERROR
        if f == "NA":
            return ERROR
        if f in ("SUM", "MIN", "MAX"):
            pick = {"SUM": lambda a, b: a + b, "MIN": min, "MAX": max}[f]
            return aggregate(args, sid, env, pick)
        if f == "NPV":
            rate = number(execute(args[0], sid, env))
            if rate is ERROR:
                return ERROR
            flows = []
            for arg in args[1:]:
                for v in values_of(arg, sid, env):
                    if v is ERROR:
                        return ERROR
                    if isinstance(v, float) and not isinstance(v, bool):
                        flows.append(v)
            return sum(v / (1 + rate) ** (i + 1) for i, v in enumerate(flows))
        if f == "LET":
            scope = dict(env)
            for binding, value in zip(args[:-1:2], args[1:-1:2], strict=True):
                if binding[0] != "name":
                    raise Unsupported(f"LET binding {binding}")
                # A reference binding stays a reference: LET(x,A1,...) does not read A1.
                scope[binding[1]] = (("ref", reference(value, sid, scope)) if is_reference(value, scope)
                                     else ("val", execute(value, sid, scope)))
            return execute(args[-1], sid, scope)
        if f in ("ROW", "COLUMN"):
            (_, row, col), _ = reference(args[0], sid, env)
            return float(row if f == "ROW" else col)
        if f == "ISREF":
            return is_reference(args[0], env)
        if f == "FORMULATEXT":
            lo, hi = reference(args[0], sid, env)
            if lo != hi:
                raise Unsupported("FORMULATEXT over an area")
            raw = writes.get(lo, "")
            return raw if raw.startswith("=") else ERROR
        if f == "CELL":
            lo, _ = reference(args[1], sid, env)
            info = execute(args[0], sid, env)
            if info is ERROR:
                return ERROR
            if info.upper() in METADATA_INFO:
                return float({"COL": lo[2], "ROW": lo[1]}.get(info.upper(), 0))
            if info.upper() in VALUE_INFO:
                value = read(lo)
                return ERROR if value is ERROR else value
            raise Unsupported(f"CELL info {info}")
        if f in ("INDIRECT", "OFFSET"):
            lo, hi = reference(node, sid, env)
            if lo != hi:
                raise Unsupported("only aggregates consume areas in this trace grammar")
            return read(lo)
        raise Unsupported(f"unsupported executed expression: {node}")

    for key in sorted(writes, reverse=reverse):
        read(key)
    return discovered


def freeze(stock, sheets, names, writes, *, labels=None, parse_errors=None, executed=None,
           reverse_members=None):
    """Freeze expected values: static SCCs (M3) are integrity findings only; executed pins are cut.

    `executed` is a hand ruling. Where the walker understands the syntax it must agree;
    where it does not (M3's whole columns, intersections, spills, names, LAMBDA), the
    ruling stands alone and the pristine control below still has to accept it.
    """
    original, parsed = snapshot(stock, sheets, names, writes)
    invalid = set(map(tuple, parsed["parse_errors"]))
    if parse_errors is not None:
        assert invalid == set(parse_errors)
    else:
        assert not invalid, parsed["parse_errors"]
    if labels is None:
        graph, _ = static_graph(original, parsed)
        static = sorted(_components(graph))
    else:
        # CHIS-33 hand-ruled syntax beyond the M3 Python parser's grammar
        # (whole columns, geometric intersection, spill postfix, named LAMBDA).
        static = sorted(tuple(sorted(map(tuple, group))) for group in labels)
    try:
        pinned = deep(executed_members, writes, sheets, invalid=invalid)
        reverse = deep(executed_members, writes, sheets, invalid=invalid, reverse=True)
        assert reverse == (pinned if reverse_members is None else reverse_members), (reverse, pinned)
        if executed is not None:
            assert pinned == set(executed), (pinned, executed)
    except Unsupported:
        if executed is None:
            raise
        pinned = set(executed)
    cut = {**writes, **{a: "=M5Sentinel!$A$1" for a in pinned}, SENTINEL: "=A1"}
    _, isolated = snapshot(stock, [*sheets, (SENTINEL[0], "M5Sentinel")], names, cut)
    values = {tuple(c[:3]): c[4] for c in isolated["cells"]}
    assert values.pop(SENTINEL) == CIRC
    assert all(values[a] == CIRC for a in pinned)
    # Pristine control: with the predicted members cut to #N/A, pristine IronCalc must find
    # no further loop anywhere, and every other value must match the sentinel copy.
    _, control = snapshot(stock, sheets, names, {**writes, **{a: "=NA()" for a in pinned}})
    na = ["error", "#N/A"]
    for c in control["cells"]:
        a, v = tuple(c[:3]), c[4]
        assert v != CIRC, f"pristine closes a loop the executed-read rule missed at {a}"
        assert v == values.get(a, ["blank"]) or (v == na and values.get(a) == CIRC), (a, v, values.get(a))
    if pinned:
        assert any(c[4] == CIRC for c in parsed["cells"]), "predicted loop never runs in pristine"
    return values, static, pinned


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
