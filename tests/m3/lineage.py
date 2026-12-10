"""Independent direct-value reads, resolved from syntax and an upstream snapshot."""

import operator
import re
import struct
from functools import lru_cache


_TOKEN = re.compile(
    r'''\s*(?:"(?:[^"]|"")*"|'(?:[^']|'')*'|\#(?:DIV/0!|N/A|CIRC!|REF!|VALUE!|NAME\?|NUM!|NULL!)'''
    r'''|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[$A-Za-z_][$\w.]*|<=|>=|<>|[()+*/^&,:!<>=-])'''
)
_A1 = re.compile(r"(\$?)([A-Z]{1,3})(\$?)([1-9][0-9]*)")
_CELL_TEXT = r"\$?[A-Za-z]{1,3}\$?[1-9][0-9]*"
_INDIRECT = re.compile(
    rf"(?:(?P<sheet>'(?:[^']|'')+'|[\w.]+)!)?(?P<first>{_CELL_TEXT})(?::(?P<end>{_CELL_TEXT}))?"
)
_PRECEDENCE = {
    "=": 1, "<>": 1, "<": 1, ">": 1, "<=": 1, ">=": 1,
    "&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5, ":": 7,
}
_EAGER = {"SUM", "MIN", "MAX", "ROUND", "ABS", "AVERAGE", "SEQUENCE"}


@lru_cache(maxsize=16384)
def parse(raw):
    """Pratt parser for the explicitly scoped gate grammar, not an Excel evaluator."""
    source = (raw[1:] if raw.startswith("=") else raw).strip()
    tokens = []
    pos = 0
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        if not match:
            raise ValueError(f"unsupported formula token in {raw!r} at {pos}")
        tokens.append(match[0].lstrip())
        pos = match.end()
    tokens.append(None)
    i = 0

    def take(expected):
        nonlocal i
        if tokens[i] != expected:
            raise ValueError(f"expected {expected!r} in {raw!r}, got {tokens[i]!r}")
        i += 1

    def expr(minimum=0):
        nonlocal i
        token = tokens[i]
        if token is None:
            raise ValueError(f"missing expression in {raw!r}")
        i += 1
        if token in ("+", "-"):
            node = ("un", token, expr(6))
        elif token == "(":
            node = expr()
            take(")")
        elif tokens[i] == "!":
            take("!")
            coord = (tokens[i] or "").upper()
            if not _A1.fullmatch(coord):
                raise ValueError(f"expected qualified A1 in {raw!r}")
            i += 1
            sheet = token[1:-1].replace("''", "'") if token.startswith("'") else token
            node = ("ref", sheet, coord)
        elif tokens[i] == "(":
            take("(")
            args = []
            if tokens[i] != ")":
                args.append(expr())
                while tokens[i] == ",":
                    take(",")
                    args.append(expr())
            take(")")
            node = ("call", token.upper(), tuple(args))
        elif token[0] == '"':
            node = ("lit", "text", token[1:-1].replace('""', '"'))
        elif token.startswith("#"):
            node = ("lit", "error", token)
        elif token[0].isdigit() or token[0] == ".":
            node = ("lit", "number", float(token))
        elif _A1.fullmatch(token.upper()):
            node = ("ref", None, token.upper())
        elif token.upper() in ("TRUE", "FALSE"):
            node = ("lit", "boolean", token.upper() == "TRUE")
        elif re.fullmatch(r"[A-Za-z_]\w*", token):
            node = ("name", token.upper())
        else:
            raise ValueError(f"unsupported term {token!r} in {raw!r}")
        while (precedence := _PRECEDENCE.get(tokens[i], -1)) >= minimum:
            op = tokens[i]
            i += 1
            node = ("bin", op, node, expr(precedence + 1))
        return node

    result = expr()
    take(None)
    return result


@lru_cache(maxsize=8192)
def coordinates(token):
    _, col, _, row = _A1.fullmatch(token).groups()
    n = 0
    for char in col:
        n = n * 26 + ord(char) - ord("A") + 1
    return int(row), n


def rectangle(a, b):
    sheet, row, col = a
    other, end_row, end_col = b
    if sheet != other or sheet is None:
        return None
    r1, r2 = sorted((row, end_row))
    c1, c2 = sorted((col, end_col))
    if not (1 <= r1 <= r2 <= 1048576 and 1 <= c1 <= c2 <= 16384):
        return None
    return (sheet, r1, c1), (sheet, r2, c2)


def members(bounds):
    (s, r1, c1), (_, r2, c2) = bounds
    return ((s, r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1))


def is_reference(node):
    return (node[0] in ("ref", "name") or node[:2] == ("bin", ":")
            or (node[:2] == ("un", "+") and is_reference(node[2]))
            or node[:2] in (("call", "OFFSET"), ("call", "INDIRECT")))


_ERROR = object()


class Referee:
    def __init__(self, scenario, snapshot):
        self.sheets = {name: s for s, name in scenario["sheets"]}
        self.text_sheets = {name.upper(): s for name, s in self.sheets.items()}
        self.parse_errors = {tuple(a) for a in snapshot.get("parse_errors", [])}
        self.names = {name.upper(): expr for name, expr in scenario["names"]}
        self.cells = {(s, r, c): (raw, value, formula)
                      for s, r, c, raw, value, formula in snapshot["cells"]}
        self.spills = {tuple(child): tuple(anchor) for child, anchor in snapshot.get("spills", [])}
        self.sum_ranges = {}
        self._edges = {}

    def cell(self, point):
        return self.cells.get(point, (None, ["blank"], False))

    def text_area(self, match, sheet):
        qualifier, first, end = match.groups()
        if qualifier:
            if qualifier.startswith("'"):
                qualifier = qualifier[1:-1].replace("''", "'")
            sheet = self.text_sheets.get(qualifier.upper())
        return rectangle((sheet, *coordinates(first.upper())),
                         (sheet, *coordinates((end or first).upper())))

    def choose(self, args, sheet, reads, sums):
        """Our CHOOSE reference fixtures use scalar numeric indices only."""
        if len(args) < 2:
            return None
        index = self.scalar(args[0], sheet, reads, sums)
        if index is _ERROR:
            return None
        if type(index) is not float:
            raise ValueError("unsupported CHOOSE reference index")
        index = int(index)
        return args[index] if 1 <= index < len(args) else None

    def resolve(self, node, sheet, reads, sums):
        """Resolve an address operand. Collect selectors, not the base cell's value."""
        kind = node[0]
        if kind == "ref":
            sid = self.sheets.get(node[1]) if node[1] is not None else sheet
            addr = (sid, *coordinates(node[2]))
            return rectangle(addr, addr)
        if kind == "name":
            expr = self.names[node[1]]
            match = _INDIRECT.fullmatch(expr.strip())
            return (self.text_area(match, None) if match
                    else self.resolve(parse(expr), sheet, reads, sums))
        if node[:2] == ("un", "+"):
            return self.resolve(node[2], sheet, reads, sums)
        if node[:2] == ("call", "CHOOSE"):
            arm = self.choose(node[2], sheet, reads, sums)
            if arm is not None and (is_reference(arm) or arm[:2] == ("call", "CHOOSE")):
                return self.resolve(arm, sheet, reads, sums)
            if arm is not None:
                self.collect(arm, sheet, reads, sums)
            return None
        if node[:2] == ("bin", ":"):
            left, right = node[2:]
            a = self.resolve(left, sheet, reads, sums)
            rhs_sheet = a[0][0] if a and left[0] == right[0] == "ref" else sheet
            b = self.resolve(right, rhs_sheet, reads, sums)
            return rectangle(a[0], b[1]) if a and b else None
        if node[:2] == ("call", "INDIRECT"):
            (arg,) = node[2]
            text = self.scalar(arg, sheet, reads, sums)
            match = _INDIRECT.fullmatch(text.strip()) if isinstance(text, str) else None
            return self.text_area(match, sheet) if match else None
        if node[:2] == ("call", "OFFSET"):
            base, row, col, *shape = node[2]
            bounds = self.resolve(base, sheet, reads, sums)
            if not bounds:
                return None
            (sid, r1, c1), (_, r2, c2) = bounds
            dims = []
            for arg in (row, col, *shape):
                n = self.scalar(arg, sheet, reads, sums)
                if n is _ERROR:
                    return None
                dims.append(n)
            dr, dc = map(int, dims[:2])
            size = [1 if 0 < n < 1 else int(n) for n in dims[2:]]
            h = size[0] if size else r2 - r1 + 1
            w = size[1] if len(size) == 2 else c2 - c1 + 1
            if min(h, w) <= 0:
                return None
            start = (sid, r1 + dr, c1 + dc)
            return rectangle(start, (sid, start[1] + h - 1, start[2] + w - 1))
        raise ValueError(f"not a reference expression: {node!r}")

    def scalar(self, node, sheet, reads, sums):
        """Only for scalar selectors. Formula cell values always come from the oracle."""
        if node[:2] == ("call", "CHOOSE"):
            arm = self.choose(node[2], sheet, reads, sums)
            return _ERROR if arm is None else self.scalar(arm, sheet, reads, sums)
        if is_reference(node):
            area = self.resolve(node, sheet, reads, sums)
            if not area:
                return _ERROR
            if area[0] != area[1]:
                raise ValueError(f"nonscalar selector: {node!r}")
            addr = area[0]
            reads.add(addr)
            tag, *v = self.cell(addr)[1]
            if tag == "number":
                return struct.unpack(">d", bytes.fromhex(v[0]))[0]
            if tag == "blank":
                return 0.0
            return _ERROR if tag == "error" else v[0]
        if node[0] == "lit":
            return _ERROR if node[1] == "error" else node[2]
        if node[:2] == ("call", "SUM"):
            numbers, failed = [], False
            for arg in node[2]:
                if not is_reference(arg):
                    raise ValueError(f"unsupported SUM selector argument: {arg!r}")
                area = self.resolve(arg, sheet, reads, sums)
                if area is None:
                    failed = True
                    continue
                sums.append(area)
                for addr in members(area):
                    reads.add(addr)
                    tag, *v = self.cell(addr)[1]
                    if tag == "number":
                        numbers.append(struct.unpack(">d", bytes.fromhex(v[0]))[0])
                    elif tag == "error":
                        failed = True
            return _ERROR if failed else sum(numbers, 0.0)
        if node[:2] == ("call", "ABS"):
            (arg,) = node[2]
            n = self.scalar(arg, sheet, reads, sums)
            return _ERROR if n is _ERROR else abs(n)
        if node[0] == "un":
            n = self.scalar(node[2], sheet, reads, sums)
            return n if n is _ERROR or node[1] == "+" else -n
        if node[0] == "bin":
            a = self.scalar(node[2], sheet, reads, sums)
            b = self.scalar(node[3], sheet, reads, sums)
            if a is _ERROR or b is _ERROR:
                return _ERROR
            if node[1] == "&":
                return _text(a) + _text(b)
            if node[1] == "^":
                if not b.is_integer():
                    raise ValueError(f"unsupported noninteger power selector: {node!r}")
                if a == 0 and b <= 0:
                    return _ERROR
                try:
                    return a ** b
                except OverflowError:
                    return _ERROR
            op = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv,
                  "=": operator.eq, "<>": operator.ne, "<": operator.lt, ">": operator.gt,
                  "<=": operator.le, ">=": operator.ge}[node[1]]
            return op(a, b)
        raise ValueError(f"unsupported scalar selector: {node!r}")

    def collect(self, node, sheet, reads, sums, sum_arg=False):
        if is_reference(node):
            bounds = self.resolve(node, sheet, reads, sums)
            if bounds:
                reads.update(members(bounds))
                if sum_arg:
                    sums.append(bounds)
        elif node[0] == "call":
            _, name, args = node
            if name == "CHOOSE":
                arm = self.choose(args, sheet, reads, sums)
                if arm is not None:
                    self.collect(arm, sheet, reads, sums, sum_arg=sum_arg)
            elif name == "IF":
                condition = self.scalar(args[0], sheet, reads, sums)
                if condition is not _ERROR:
                    if not isinstance(condition, (bool, float)):
                        raise ValueError(f"unsupported IF predicate {condition!r}")
                    if condition or len(args) == 3:
                        self.collect(args[1 if condition else 2], sheet, reads, sums)
            elif name in _EAGER:
                for arg in args:
                    self.collect(arg, sheet, reads, sums, sum_arg=name == "SUM")
            else:
                raise ValueError(f"unsupported function: {name}")
        elif node[0] in ("bin", "un"):
            for expr in node[2:]:
                self.collect(expr, sheet, reads, sums)
        elif node[0] != "lit":
            raise ValueError(f"unsupported AST: {node!r}")

    def direct(self, addr):
        if addr not in self._edges:
            raw, _, formula = self.cell(addr)
            reads, sums = set(), []
            if formula and addr not in self.parse_errors:
                self.collect(parse(raw), addr[0], reads, sums)
            elif addr in self.spills:
                reads.add(self.spills[addr])
            self._edges[addr] = reads
            if sums:
                self.sum_ranges[addr] = sums
        return self._edges[addr]

    def graph(self):
        return {addr: self.direct(addr) for addr, (_, _, f) in self.cells.items()
                if f or addr in self.spills}


def _text(value):
    if isinstance(value, bool):
        return str(value).upper()
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("concatenated numeric selectors must be integers")
        return str(int(value))
    return value


def direct_graph(scenario, snapshot):
    return Referee(scenario, snapshot).graph()


def proof(referee, target, last_tx):
    pending, nodes = [tuple(target)], {}
    while pending:
        addr = pending.pop()
        if addr in nodes:
            continue
        raw, value, formula = referee.cell(addr)
        deps = sorted(referee.direct(addr))
        nodes[addr] = {"cell": list(addr), "value": value, "formula": raw if formula else None,
                       "reads": list(map(list, deps)),
                       "last_tx": None if formula or addr in referee.spills else last_tx.get(addr)}
        pending.extend(deps)
    return {"target": list(target), "nodes": [nodes[addr] for addr in sorted(nodes)]}


def proofs(scenario, snapshots):
    last_tx, result = {}, []
    for tx, (step, snap) in enumerate(zip(scenario["steps"], snapshots, strict=True), 1):
        for s, r, c, _ in step["cells"]:
            last_tx[s, r, c] = tx
        oracle = Referee(scenario, snap)
        result.append([proof(oracle, addr, last_tx) for addr in step["targets"]])
    return result


def lineage_cases():
    def step(cells, targets):
        return {"cells": [list(x) for x in cells], "targets": [list(x) for x in targets]}

    sheets = [[1, "Sheet1"], [47, "Rate Table"], [9, "Outputs"]]
    names = [["DeskRate", "'Rate Table'!$A$2"], ["Basis", "'Rate Table'!$A$2:$A$3"]]
    root = (9, 1, 1)
    leaf, clear, untouched = (47, 2, 1), (47, 3, 1), (47, 4, 1)
    queried = [root, clear, untouched, leaf]
    yield "signed-diamond-and-journal", {
        "sheets": sheets, "names": names,
        "steps": [
            step([(*leaf, "8"), (*clear, "1"), (1, 1, 2, "+DeskRate"),
                  (1, 2, 2, "-'Rate Table'!$A$2"), (1, 3, 2, "=SUM(Basis)"),
                  (*root, "=SUM(Sheet1!$B$1:B3)+'Rate Table'!A4+DeskRate")], queried),
            step([(*clear, ""), (*leaf, "99"), (*leaf, "8")], queried),
            step([], queried),
            step([(*clear, "")], queried),
        ],
    }

    # All targets of the initial retarget have equal numeric values; output-only
    # checks cannot tell whether a stale dynamic edge survived.
    source = [(47, row, col, str(n)) for row, col, n in
              [(2, 2, 5), (3, 2, 5), (4, 2, 5), (5, 2, 5), (3, 3, 5), (4, 3, 5)]]
    row, height, switch = (1, 1, 1), (1, 2, 1), (1, 3, 1)
    out = [(1, 1, 5), (1, 2, 5), (47, 3, 5), (1, 4, 5)]
    yield "live-resolved-reads", {
        "sheets": sheets, "names": [],
        "steps": [
            step([*source, (*row, "2"), (*height, "2"), (*switch, "TRUE"),
                  (1, 1, 3, '="\'Rate Table\'!B"&A1'),
                  (*out[0], "=INDIRECT(C1)"),
                  (*out[1], "=SUM(OFFSET('Rate Table'!B1,A1,0,A2,1))"),
                  (*out[2], "=SUM(B2:OFFSET(B1,Sheet1!A1,1))"),
                  (*out[3], "=IF(A3,E1,E2)")], out),
            step([(*row, "3"), (*switch, "FALSE")], out),
            step([(*row, "4"), (*height, "1")], out),
            step([(1, 1, 3, "Missing!A1")], out),
        ],
    }

    a, b, c, driver = (1, 1, 1), (47, 1, 1), (9, 1, 1), (9, 2, 1)
    yield "active-branch-cycle-and-escape", {
        "sheets": sheets, "names": [],
        "steps": [
            step([(*a, "=IF(Outputs!A2>0,'Rate Table'!A1,B2)"), (*b, "=Outputs!A1"),
                  (*c, "=Sheet1!A1+1"), (*driver, "0")], [b, a]),
            step([(*driver, "1")], [c, a, b]),
            step([(*driver, "0")], [c, b]),
        ],
    }

    size, anchor, child, reader = (1, 1, 1), (1, 2, 2), (1, 4, 2), (1, 1, 4)
    yield "spill-ownership-and-vacated-input", {
        "sheets": [[1, "Sheet1"]], "names": [],
        "steps": [
            step([(*size, "3"), (*anchor, "=SEQUENCE(A1)"), (*reader, "=B4+1"),
                  (*child, "3")], [reader, child, anchor]),
            step([(*child, "")], [reader, child, anchor]),
            step([(*size, "1")], [reader, child, anchor]),
            step([(*size, "3")], [reader, child, anchor]),
        ],
    }


def check_lineage_controls(name, scenario, snapshots):
    """Independent oracle sentinels: guard against a misspelled formula passing as #ERROR!."""
    expected = {
        "signed-diamond-and-journal": [
            [17, 1, None, 8], [16, None, None, 8], [16, None, None, 8], [16, None, None, 8]],
        "live-resolved-reads": [[5, 10, 15, 5], [5, 10, 25, 10], [5, 5, 30, 5],
                                ["#REF!", 5, 30, 5]],
        # The cycle step is deliberately free of expected error-placement assertions.
        "active-branch-cycle-and-escape": [[1, 0], None, [1, 1]],
        "spill-ownership-and-vacated-input": [[4, 3, "#SPILL!"], [4, 3, 1], [1, None, 1], [4, 3, 1]],
    }
    if name not in expected:
        return
    for step, snapshot, wants in zip(scenario["steps"], snapshots, expected[name], strict=True):
        if wants is None:
            continue
        oracle = Referee(scenario, snapshot)
        for addr, want in zip(step["targets"], wants, strict=True):
            value = oracle.cell(tuple(addr))[1]
            tag = (["blank"] if want is None else ["error", want] if isinstance(want, str)
                   else ["number", struct.pack(">d", want).hex()])
            if value != tag:
                raise AssertionError(f"{name}: upstream {addr} is {value}, expected {tag}")
