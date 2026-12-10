"""Shared syntax and reference resolution for the M2 fixture language."""

from functools import lru_cache
import re


ADDRESS = re.compile(r"(?:(?:'((?:[^']|'')+)'|([^\W\d]\w*))!)?\$?([A-Za-z]{1,3})\$?([1-9]\d*)")
TOKEN = re.compile(
    rf"""(?P<ref>{ADDRESS.pattern})(?![\w(])|(?P<string>"(?:[^"]|"")*")"""
    r"|(?P<number>\d+(?:\.\d+)?)|(?P<name>[^\W\d]\w*)|(?P<op><=|>=|<>|[-+*/<>=:,()])"
)
PRECEDENCE = {"=": 1, "<": 1, ">": 1, "<=": 1, ">=": 1, "<>": 1,
              "+": 2, "-": 2, "*": 3, "/": 3, ":": 4}


@lru_cache(65536)
def address(text):
    m = ADDRESS.fullmatch(text)
    if not m:
        return None
    quoted, name, letters, row = m.groups()
    col = 0
    for letter in letters.upper():
        col = col * 26 + ord(letter) - 64
    return ((quoted or name or "").replace("''", "'").casefold(), int(row), col)


@lru_cache(65536)
def parse(raw):
    tokens = []
    pos = 1
    while pos < len(raw):
        if raw[pos].isspace():
            pos += 1
            continue
        m = TOKEN.match(raw, pos)
        if not m:
            raise ValueError(f"unhandled M2 fixture syntax at {raw[pos:]!r} in {raw!r}")
        tokens.append((m.lastgroup, m[0]))
        pos = m.end()
    tokens.append(("end", ""))
    i = 0

    def take(text):
        nonlocal i
        if tokens[i][1] != text:
            raise ValueError(f"expected {text!r} in fixture {raw!r}")
        i += 1

    def expression(level=0):
        nonlocal i
        kind, word = tokens[i]
        i += 1
        if word == "(":
            node = expression()
            take(")")
        elif word in ("+", "-"):
            node = ("unary", word, expression(4))
        elif kind == "ref":
            node = ("ref", address(word))
        elif kind == "string":
            node = ("value", word[1:-1].replace('""', '"'))
        elif kind == "number":
            node = ("value", float(word))
        elif kind == "name":
            node = ("name", word.upper())
        else:
            raise ValueError(f"unexpected token {word!r} in fixture {raw!r}")
        while tokens[i][1] == "(":
            take("(")
            args = []
            if tokens[i][1] != ")":
                args.append(expression())
                while tokens[i][1] == ",":
                    take(",")
                    args.append(expression())
            take(")")
            node = (("call", node[1], *args) if node[0] == "name"
                    else ("call", "APPLY", node, *args))
        while (op := tokens[i][1]) in PRECEDENCE and PRECEDENCE[op] >= level:
            i += 1
            node = ("binary", op, node, expression(PRECEDENCE[op] + 1))
        return node

    root = expression()
    take("")
    return root


UNKNOWN = object()
VOLATILES = {"NOW", "TODAY", "RAND", "RANDBETWEEN", "RANDARRAY"}


def dependencies(raw, sheet, catalog, scalar):
    """Return static precedents, provably selected read edges, volatile/catalog flags.

    Static includes both lazy arms. For detecting a changed entry to a cycle,
    don't infer a selected edge through an unknown IF condition. INDIRECT,
    OFFSET and SUMIFS here cover the reference-producing forms in the fixtures.
    """
    static, selected = set(), set()
    host_inputs = set()
    metadata = False

    def resolve(addr, default):
        if addr is None:
            return None
        name, r, c = addr
        sid = catalog.get(name) if name else default
        return None if sid is None else (sid, r, c)

    def value(node):
        kind = node[0]
        if kind == "value":
            return node[1]
        if kind == "name":
            return {"TRUE": True, "FALSE": False}.get(node[1], UNKNOWN)
        if kind == "ref":
            p = resolve(node[1], sheet)
            return scalar(p) if p else UNKNOWN
        return UNKNOWN

    def add(p, active):
        if p is not None:
            static.add(p)
            if active:
                selected.add(p)

    def walk(node, active=True):
        nonlocal metadata
        kind = node[0]
        if kind == "ref":
            add(resolve(node[1], sheet), active)
        elif kind == "binary" and node[1] == ":":
            a, b = node[2:]
            if a[0] != "ref" or b[0] != "ref":
                raise ValueError(f"unsupported fixture range {raw!r}")
            start = resolve(a[1], sheet)
            end = resolve(b[1], start[0]) if start else None
            if start and end and start[0] == end[0]:
                s, r, c = start
                for y in range(min(r, end[1]), max(r, end[1]) + 1):
                    for x in range(min(c, end[2]), max(c, end[2]) + 1):
                        add((s, y, x), active)
                return (abs(r - end[1]) + 1, abs(c - end[2]) + 1)
        elif kind in ("binary", "unary"):
            for child in node[2:]:
                walk(child, active)
        elif kind == "call":
            name, *args = node[1:]
            if name in VOLATILES:
                host_inputs.add("clock_ms" if name in {"NOW", "TODAY"} else "seed")
            metadata |= name == "INFO" and args == [("value", "numfile")]
            if name == "IF":
                test = value(args[0])
                walk(args[0], active)
                for i, arm in enumerate(args[1:]):
                    walk(arm, active and isinstance(test, (float, int)) and bool(test) == (i == 0))
            elif name == "IFERROR":
                walk(args[0], active)
                walk(args[1], False)
            elif name == "CHOOSE":
                index = value(args[0])
                walk(args[0], active)
                for i, arm in enumerate(args[1:], 1):
                    walk(arm, active and isinstance(index, (int, float)) and int(index) == i)
            elif name == "INDIRECT":
                walk(args[0], active)
                target = value(args[0])
                if isinstance(target, str):
                    add(resolve(address(target), sheet), active)
                elif target is UNKNOWN:
                    raise ValueError(f"unresolved fixture INDIRECT selector: {raw}")
            elif name == "OFFSET":
                base, dy, dx = args
                walk(dy, active)
                walk(dx, active)
                p = resolve(base[1], sheet)
                y, x = value(dy), value(dx)
                if not p or not isinstance(y, (int, float)) or not isinstance(x, (int, float)):
                    raise ValueError(f"unresolved fixture OFFSET: {raw}")
                add((p[0], p[1]+int(y), p[2]+int(x)), active)
            elif name == "SUMIFS":
                h, w = walk(args[0], active)
                for criterion, test in zip(args[1::2], args[2::2], strict=True):
                    s, r, c = resolve(criterion[1], sheet)
                    for y in range(r, r+h):
                        for x in range(c, c+w):
                            add((s, y, x), active)
                    walk(test, active)
            else:
                for child in args:
                    walk(child, active)
        return (1, 1)

    walk(parse(raw))
    return static, selected, host_inputs, metadata
