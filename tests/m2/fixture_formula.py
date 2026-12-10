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
ERROR = object()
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
        if node[:2] == ("call", "CONCAT"):
            parts = [value(arg) for arg in node[2:]]
            if all(isinstance(part, str) for part in parts):
                return "".join(parts)
        if node[:2] == ("binary", "/"):
            a, b = (value(arg) for arg in node[2:])
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                return a / b if b else ERROR
        return UNKNOWN

    def add(p, active):
        if p is not None:
            static.add(p)
            if active:
                selected.add(p)

    def area(node, active):
        if node[0] == "ref":
            p = resolve(node[1], sheet)
            return (p, p) if p else None
        if node[:2] == ("binary", ":") and all(n[0] == "ref" for n in node[2:]):
            a = resolve(node[2][1], sheet)
            b = resolve(node[3][1], a[0]) if a else None
            if a and b and a[0] == b[0]:
                return ((a[0], min(a[1], b[1]), min(a[2], b[2])),
                        (a[0], max(a[1], b[1]), max(a[2], b[2])))
            return None
        if node[:2] == ("call", "OFFSET"):
            base, dy, dx = node[2:]
            walk(dy, active)
            walk(dx, active)
            p = resolve(base[1], sheet)
            y, x = value(dy), value(dx)
            if not p or not isinstance(y, (int, float)) or not isinstance(x, (int, float)):
                raise ValueError(f"unresolved fixture OFFSET: {raw}")
            q = (p[0], p[1] + int(y), p[2] + int(x))
            return q, q
        if node[:2] == ("call", "INDIRECT"):
            walk(node[2], active)
            text = value(node[2])
            if text is UNKNOWN:
                raise ValueError(f"unresolved fixture INDIRECT selector: {raw}")
            if not isinstance(text, str):
                return None
            start, colon, end = text.partition(":")
            a = resolve(address(start), sheet)
            b = resolve(address(end), a[0]) if colon and a else a
            if a and b and a[0] == b[0]:
                return ((a[0], min(a[1], b[1]), min(a[2], b[2])),
                        (a[0], max(a[1], b[1]), max(a[2], b[2])))
            return None
        raise ValueError(f"unsupported fixture reference {node} in {raw}")

    def walk(node, active=True):
        nonlocal metadata
        kind = node[0]
        if kind == "ref" or node[:2] in (("binary", ":"), ("call", "OFFSET"), ("call", "INDIRECT")):
            rect = area(node, active)
            if rect:
                start, end = rect
                s, r, c = start
                for y in range(r, end[1] + 1):
                    for x in range(c, end[2] + 1):
                        add((s, y, x), active)
                return (end[1] - r + 1, end[2] - c + 1)
        elif kind in ("binary", "unary"):
            for child in node[2:]:
                walk(child, active)
        elif kind == "call":
            name, *args = node[1:]
            if name in VOLATILES:
                host_inputs.add("clock_ms" if name in {"NOW", "TODAY"} else "seed")
            if name == "INFO" and len(args) == 1:
                query = value(args[0])
                metadata |= isinstance(query, str) and query.lower() == "numfile"
            if name == "IF":
                test = value(args[0])
                walk(args[0], active)
                for i, arm in enumerate(args[1:]):
                    walk(arm, active and isinstance(test, (float, int)) and bool(test) == (i == 0))
            elif name == "IFERROR":
                walk(args[0], active)
                walk(args[1], active and value(args[0]) is ERROR)
            elif name == "CHOOSE":
                index = value(args[0])
                walk(args[0], active)
                for i, arm in enumerate(args[1:], 1):
                    walk(arm, active and isinstance(index, (int, float)) and int(index) == i)
            elif name in ("SUMIFS", "COUNTIFS", "SUMIF"):
                if name == "SUMIFS":
                    driver, pairs = args[0], args[1:]
                elif name == "COUNTIFS":
                    driver, pairs = args[0], args
                else:
                    driver, pairs = args[-1] if len(args) == 3 else args[0], args[:2]
                h, w = walk(driver, active)
                for criterion, test in zip(pairs[::2], pairs[1::2], strict=True):
                    rect = area(criterion, active)
                    if not rect:
                        raise ValueError(f"unresolved fixture criteria range: {raw}")
                    s, r, c = rect[0]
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
