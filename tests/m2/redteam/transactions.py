"""Ordered batch rejection, conditional cycles, and accepted-history replay."""

from struct import pack


def put(p, raw):
    s, r, c = p
    return dict(op="set", sheet_id=s, row=r, col=c, input=raw)


def add(id_, name):
    return dict(op="add_sheet", sheet_id=id_, name=name)


def num(n):
    return ["number", pack(">d", n).hex()]


def batch(ops, *checks, **kw):
    return dict(ops=ops, witness=[[*p, value] for p, value in checks],
                clock_ms=kw.pop("clock_ms", 0), seed=kw.pop("seed", 0), **kw)


def ordered_rejections():
    high_id = 2**32 - 1
    a, b = (1, 1, 1), (1, 1, 2)
    x, last = (high_id, 1, 1), (high_id, 1048576, 16384)
    new = add(high_id, "Straße")
    # Unicode, ASCII control bytes and apostrophe are distinct journal bytes.
    raw = "'\x00λ\t\"\\\n"
    return dict(name="ordered-rejections-durable-retry", cells=[a, b, x, last], batches=[
        batch([put(a, "3"), put(b, "=A1+1")], (b, num(4)), cone=1),
        batch([put(a, "=B1"), put(x, "8"), new], (b, num(4)), reject=True),
        batch([new, put(x, "=Sheet1!A1"), put(a, "=B1"), add(9, "STRASSE")],
              (b, num(4)), reject=True),
        batch([new, put(a, ""), put(last, raw), put((high_id, 1048576, 16385), "1")],
              (a, num(3)), (b, num(4)), reject=True),
        batch([new, put(x, "=Sheet1!B1"), put(a, "=B1"), put(a, "5"),
               put(last, raw)], (a, num(5)), (b, num(6)), (x, num(6)),
              (last, ["text", raw[1:]]), clock_ms=-1200, seed=2**63 - 1, cone=2),
        batch([put(a, "=B1"), put(last, ""), put(last, raw), put(a, "5")],
              (b, num(6)), (last, ["text", raw[1:]]), cone=2),
        batch([put(x, "1"), put(last, "bad")], (x, num(6)), reject=True, seed=2**63),
        batch([], (b, num(6)), (x, num(6)), cone=0),
    ])


def ordered_cycles():
    a, b, c, switch, leaf = [(1, 1, j) for j in range(1, 6)]
    circ = ["error", "#CIRC!"]
    return dict(name="ordered-conditional-range-cycle", cells=[a, b, c, switch, leaf], batches=[
        batch([put(switch, "0"), put(b, "=SUM(A1:A2)"), put(c, "=B1+1"),
               put(a, "=IF(D1,C1,7)"), put(leaf, "=C1*10")],
              (a, num(7)), (b, num(7)), (c, num(8)), (leaf, num(80)), cone=4),
        batch([put(switch, "1"), put(a, "5"), put(a, "=IF(D1,C1,7)")],
              (a, circ), (b, circ), (c, circ), (leaf, circ), cone=4, cycle=True),
        batch([put(c, "9"), put(b, "8"), put((1, 0, 3), "bad")],
              (b, circ), (leaf, circ), reject=True),
        batch([put(a, "=A1"), put(c, "9"), put(a, "=IF(D1,C1,7)")],
              (a, num(9)), (b, num(9)), (c, num(9)), (leaf, num(90)), cone=3),
        batch([put(c, "=B1+1"), put(switch, "0"), put(c, "=B1+1")],
              (a, num(7)), (b, num(7)), (c, num(8)), (leaf, num(80)), cone=4),
        batch([put(switch, "1"), put(switch, "0")], (leaf, num(80)), cone=4),
    ])


def cycle_entry_order():
    a, b, c, d = [(1, 1, j) for j in range(1, 5)]
    circ = ["error", "#CIRC!"]
    return dict(name="cycle-entry-from-earlier-dependent", cells=[a, b, c, d], batches=[
        batch([put(a, "=D1"), put(b, "4"), put(c, "=ISERROR(B1)"), put(d, "=B1+C1")],
              (a, num(4)), (c, ["boolean", False]), cone=3),
        batch([put(b, "=D1")],
              (a, circ), (b, circ), (c, ["boolean", True]), (d, circ), cone=4, cycle=True),
        batch([put(d, "0"), put(b, "4"), put((0, 1, 1), "bad")],
              (b, circ), (c, ["boolean", True]), reject=True),
        batch([put(d, "=D1"), put(b, "4"), put(d, "=B1+C1")],
              (a, num(4)), (b, num(4)), (c, ["boolean", False]), (d, num(4)), cone=3),
    ])


def scenarios():
    return [ordered_rejections(), ordered_cycles(), cycle_entry_order()]
