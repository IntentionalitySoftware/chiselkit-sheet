"""Fixed CHIS-33 rulings, dynamic/entropy histories, and proptest graph rendering."""

from dataclasses import dataclass
from math import floor

from rules import CIRC, SHEET, addr, batch, draw, freeze, num, op, snapshot
from static_integrity import CYCLE, cases as m3_cases


@dataclass
class Case:
    label: str
    tier: int
    request: dict
    values: dict
    groups: list
    errors: tuple = ()


def book(stock, label, sheets, history, *, names=(), tier=0, **rules):
    state = {}
    batches = []
    for tx, edits in enumerate(history):
        ops = [dict(op="add_sheet", sheet_id=sid, name=n) for sid, n in sheets[1:]] if not tx else []
        for a, raw in edits.items():
            ops.append(op(a, raw))
            if raw:
                state[a] = raw
            else:
                state.pop(a, None)
        batches.append(batch(ops))
    values, groups, dynamic = freeze(stock, sheets, names, state, **rules)
    return Case(label, tier, dict(batches=batches, names=names), values, groups), dynamic


def at(mapping):
    return {addr(a): v for a, v in mapping.items()}


def m3_histories(stock):
    for name, names, states in m3_cases():
        steps = []
        for i, (writes, flags, invalid) in enumerate(states, 1):
            steps.append(at(writes))
            groups = [flag["cells"] for flag in flags if flag["kind"] == CYCLE]
            dynamic = name == "dynamic-target-vs-textual-base" and i <= 2
            case, closed = book(stock, f"CHIS-33/{name}/tx{i}", [SHEET], steps, tier=3, names=names,
                                labels=groups, parse_errors=invalid, dynamic=dynamic)
            if dynamic:
                assert closed == ({addr("A1"), addr("C1")} if i == 1 else set())
            yield case


def dynamic_histories(stock):
    base = {"A1": '=IFERROR(INDIRECT(C1),41)', "C1": "B1",
            "B1": "=IFERROR(D1,42)", "D1": "=IF(F1,A1,13)", "F1": "1",
            "G1": "=IFERROR(A1,71)", "H1": "=ISERROR(B1)", "I1": "=D1+2"}
    members = {addr(a) for a in ("A1", "B1", "D1")}
    histories = [
        ("retarget", [base, {"F1": "0"}, {"F1": "1", "C1": "K1", "K1": "17"},
                      {"C1": "B1"}], [members, set(), set(), members]),
        ("dormant-indirect", [{"A1": '=IF(FALSE,INDIRECT("B1"),11)', "B1": "=A1"}], [set()]),
        ("dormant-iferror", [{"A1": '=IFERROR(5,INDIRECT("B1"))', "B1": "=A1"}], [set()]),
        ("dormant-offset", [{"A1": "=CHOOSE(2,OFFSET(C1,0,-1),12)", "B1": "=A1"}], [set()]),
        ("offset-through-fallback", [
            {"A1": "=IFERROR(OFFSET(B4,-3,0),4)", "B1": "=IFERROR(A1,5)",
             "C1": "=IFERROR(B1,71)"}, {"A1": "=IFERROR(OFFSET(C4,-3,1),4)"}],
            [{addr("A1"), addr("B1")}, set()]),
        ("indirect-self", [{"B1": '=IFERROR(INDIRECT("B1"),44)', "C1": "=IFERROR(B1,17)"}],
            [{addr("B1")}]),
        ("dynamic-reference-metadata", [{"A1": '=ROW(INDIRECT("A1"))'}], [set()]),
        ("range-interior", [
            {"A1": '=IFERROR(SUM(INDIRECT("C2:E4")),73)', "D3": "=ISERROR(A1)",
             "C2": "1", "D1": "=ISERROR(D3)"},
            {"A1": "=IFERROR(SUM(OFFSET(A7,-5,2,3,3)),73)"}, {"D3": "=13"}],
            [{addr("A1"), addr("D3")}, {addr("A1"), addr("D3")}, set()]),
        ("static-dormant-path-not-executed", [
            {"A1": '=INDIRECT("B1")', "B1": "=IF(FALSE,A1,17)"}], [set()]),
    ]
    for label, steps, witnesses in histories:
        for i, membership in enumerate(witnesses):
            case, closed = book(stock, f"{label}/tx{i + 1}", [SHEET], list(map(at, steps[:i + 1])),
                                dynamic=True, tier=3)
            assert closed == membership, (label, closed, membership)
            if label == "retarget" and closed:
                assert (case.values[addr("G1")], case.values[addr("H1")],
                        case.values[addr("I1")]) == (num(71), ["boolean", True], CIRC)
            yield case
    sheets = [SHEET, (391, "East")]
    cross = {**at({"A1": '=IFERROR(INDIRECT(C1&"!B1"),4)', "C1": "East",
                   "D1": "=IFERROR(A1,11)"}),
             addr("B1", 391): '=IFERROR(INDIRECT("Sheet1!A1"),7)'}
    case, closed = book(stock, "cross-sheet-computed-destination", sheets, [cross], dynamic=True,
                        tier=3)
    assert closed == {addr("A1"), addr("B1", 391)} and case.values[addr("D1")] == num(11)
    yield case
    for member, catcher in (("A1", "B1"), ("B1", "A1")):
        writes = at({member: f'=IFERROR(INDIRECT("{member}"),{catcher})',
                     catcher: f'=IFERROR(INDIRECT("{member}"),7)'})
        alone = {addr(member)}
        both = {addr(member), addr(catcher)}
        member_first = member == "A1"
        case, closed = book(stock, f"already-pinned/{member}-self-loop", [SHEET], [writes], tier=3,
                            dynamic=True, reverse_members=both if member_first else alone)
        assert closed == (alone if member_first else both) and case.groups == []
        assert case.values[addr(catcher)] == (num(7) if member_first else CIRC)
        yield case
    tabs = [(7, "Low"), (31, "Mid"), (91, "High")]
    low, mid, high = (addr("A1", sid) for sid, _ in tabs)
    writes = {low: '=IFERROR(INDIRECT("Mid!A1"),7)', mid: '=INDIRECT("High!A1")',
              high: '=IFERROR(INDIRECT("Mid!A1"),INDIRECT("Low!A1"))'}
    for reverse_tabs in (False, True):
        order = [SHEET, *(reversed(tabs) if reverse_tabs else tabs)]
        case, closed = book(stock, f"stable-roots/reverse-tabs={reverse_tabs}", order, [writes],
                            tier=3, dynamic=True, reverse_members={mid, high})
        assert closed == {low, mid, high} and case.groups == []
        assert all(case.values[a] == CIRC for a in closed)
        yield case


def entropy(stock):
    from rules import MASK, mix
    assert mix(0x9e3779b97f4a7c15) == 0xE220A8397B1DCDAF
    assert [num(draw(0, 1, addr("A1"), k))[1] for k in (1, 2)] == [
        "3fc7acbcbcb2fa8c", "3fe9b7827562dca0"]
    sheets = [SHEET, (3700400123, "East")]
    seed = 0x6FEDCBA987654321
    assert num(draw(seed, 2, addr("B1", sheets[1][0]), 1))[1] == "3fd62dca5115433e"
    without_sibling = {}
    for sibling in (False, True):
        pairs = []
        east = sheets[1][0]
        for i in range(1, 83):
            a = addr(f"B{i}")
            pairs.append((a, f"=RAND()+B{i+1}", lambda ds, i=i: f"={ds[0]}+B{i+1}"))
        pairs.extend([
            (addr("K1"), "=RAND()-RAND()", lambda d: f"={d[0]}-{d[1]}"),
            (addr("K2"), "=IF(FALSE,RAND(),0)+RAND()", lambda d: f"=0+{d[0]}"),
            (addr("K3"), "=RAND()+K1+RAND()", lambda d: f"={d[0]}+K1+{d[1]}"),
            (addr("K4"), "=RANDBETWEEN(-8,11)", lambda d: str(floor(-8 + d[0] * 20))),
            (addr("P1"), "=RAND()+P10+RAND()", lambda d: f"={d[0]}+P10+{d[1]}"),
            (addr("P10"), "=RAND()-RAND()", lambda d: f"={d[0]}-{d[1]}"),
            (addr("B1", east), "=RAND()", lambda d: repr(d[0])),
            (addr("D3", east), "=RANDARRAY(2,2)",
             lambda d: "={" + f"{d[0]},{d[1]};{d[2]},{d[3]}" + "}"),
        ])
        if sibling:
            pairs.insert(0, (addr("A1"), "=RAND()+RAND()", lambda d: f"={d[0]}+{d[1]}"))
        writes = {a: raw for a, raw, _ in pairs}
        assert not snapshot(stock, sheets, [], writes)[1]["parse_errors"]
        batches = []
        for tx, tx_seed in enumerate((seed, seed, 0, MASK >> 1), 1):
            ops = []
            if tx == 1:
                ops.append(dict(op="add_sheet", sheet_id=east, name="East"))
                ops.extend(op(a, raw) for a, raw, _ in pairs)
            batches.append(batch(ops, tx_seed))
            cut = {a: rewrite([draw(tx_seed, tx, a, k) for k in range(1, 5)])
                   for a, _, rewrite in pairs}
            row = snapshot(stock, sheets, [], cut)[1]
            assert not row["parse_errors"]
            values = {tuple(c[:3]): c[4] for c in row["cells"]}
            assert values[addr("B1", east)] == num(draw(tx_seed, tx, addr("B1", east), 1))
            for i, a1 in enumerate(("D3", "E3", "D4", "E4"), 1):
                assert values[addr(a1, east)] == num(draw(tx_seed, tx, addr("D3", east), i))
            if not sibling:
                without_sibling[tx] = values
            else:
                assert {a: v for a, v in values.items() if a != addr("A1")} == without_sibling[tx]
            yield Case(f"entropy/sibling={sibling}/tx{tx}", 3, dict(batches=list(batches)),
                       values, [])
            if tx == 2 and not sibling:
                rejected = batch([op(addr("A1"), "=RAND()"), op(addr("Z1"), "=" + "-" * 65 + "1")],
                                 tx_seed)
                yield Case("entropy/failed-batch-preserves-tx-key", 3,
                           dict(batches=[batches[0], rejected, batches[1]]), values, [], (1,))


def depth(stock):
    for label, make in (
        ("calls", lambda n: "=" + "SUM(" * n + "7" + ")" * n),
        ("groups", lambda n: "=" + "(" * n + "7" + ")" * n),
        ("unary", lambda n: "=" + "-" * n + "7"),
        ("binary-tree", lambda n: "=7" + "+0" * n),
        ("mixed", lambda n: "=" + "SUM(" * (n // 2) + "+" * (n - n // 2) + "7" + ")" * (n // 2)),
    ):
        writes = at({"A1": make(64), "B1": "18"})
        case, _ = book(stock, "cap64/" + label, [SHEET], [writes])
        assert case.values[addr("A1")] == num(7)
        yield case
        _, unbounded = snapshot(stock, [SHEET], (), at({"Z1": make(65)}))
        assert not unbounded["parse_errors"]
        assert unbounded["cells"][0][4] == num(-7 if label == "unary" else 7)
        request = dict(batches=case.request["batches"] + [
            batch([op(addr("B1"), "29"), op(addr("Z1"), make(65))]),
            batch([op(addr("C1"), "=A1+B1")])])
        yield Case(f"cap65/{label}", 0, request,
                   {**case.values, addr("C1"): num(25)}, [], (1,))
    literal = '="(' + "SUM(" * 128 + ')"'
    case, _ = book(stock, "cap/quoted-syntax", [SHEET], [at({"A1": literal})])
    assert case.values[addr("A1")] == ["text", literal[2:-1]]
    yield case
    wide, _ = book(stock, "cap/flat-args", [SHEET], [at({"A1": "=SUM(" + ",".join(["1"] * 96) + ")"})])
    assert wide.values[addr("A1")] == num(96)
    yield wide


def fixed(stock):
    yield from m3_histories(stock)
    yield from dynamic_histories(stock)
    yield from entropy(stock)
    yield from depth(stock)
    lengths = (1, 42, 64, 151, 1023)
    for length in lengths:
        ring = {f"A{i}": f"=A{i+1}" for i in range(1, length + 1)}
        ring[f"A{length+1}"] = "=IF(FALSE,A1,7)"
        ring.update({"C1": "=A1+1", "D1": "=IF(FALSE,A1,11)"})
        c, _ = book(stock, f"chain/{length}", [SHEET], [at(ring)])
        assert c.values[addr("D1")] == num(11) and len(c.groups[0]) == length + 1
        yield c
    for k in (0, 20, 42, 60):
        w = at({"A1": "=" + "-" * k + "(A2+A3)", "A2": "=IFERROR(A1,71)",
                "A3": "=ISERROR(A1)", "C1": "=ISERROR(A1)", "D1": "=IFERROR(A1,7)"})
        c, _ = book(stock, f"CHIS-13/three-cell/{k}", [SHEET], [w], tier=3)
        assert c.groups == [(addr("A1"), addr("A2"), addr("A3"))]
        assert c.values[addr("C1")] == ["boolean", True] and c.values[addr("D1")] == num(7)
        yield c


def generated(stock, sample):
    row, shift, reverse, depth, nodes = sample
    sheets = [SHEET, (7701, "West")]
    idx = lambda i: (i + shift) % len(nodes)
    coord = lambda i: (sheets[idx(i) % 2][0], row + idx(i) // 2, 1)
    ref = lambda i: ("West" if idx(i) % 2 else "Sheet1") + f"!A{coord(i)[1]}"
    edits = {}
    for i, (kind, x, y) in enumerate(nodes):
        l, r = ref(x), ref(y)
        formula = [f"={l}", f"=SUM({l},{r})", f"=IF(FALSE,{l},7)",
                   f"=IF(TRUE,{r},{l})", f"=-({l})", f"=MIN(9,{r})",
                   f"=IF(TRUE,5,{ref(i)})", str(x + 1)][kind]
        edits[coord(i)] = formula
    if reverse:
        edits = dict(reversed(list(edits.items())))
    # An always-planted dormant SCC and its normal downstream observer ensure
    # that no lucky seed produces a property suite without a distinction.
    edits.update(at({"K1": "=IF(FALSE,West!K1,19)", "L1": "=IF(FALSE,K1,37)"}))
    edits[addr("K1", sheets[1][0])] = "=" + "SUM(" * depth + "Sheet1!K1" + ")" * depth
    for tier, observer in enumerate((None, "IFERROR({},71)", "LET(rate,0.1,NPV(rate,{}))",
                                    "ISERROR({})")):
        layer = edits.copy()
        if observer is not None:
            # The installed dispatch differs at each tier: put that family's
            # call both on the loop and downstream of it in the same workbook.
            inside, outside = f"M{row}", f"N{row}"
            layer[addr(inside)] = "=" + observer.format(ref(0))
            layer[coord(0)] = f"=IF(FALSE,Sheet1!{inside},7)"
            layer[addr(outside)] = "=" + observer.format("K1")
        case, _ = book(stock, f"graph/tier{tier}/{sample}", sheets, [layer], tier=tier)
        assert case.values[addr("K1")] == CIRC and case.values[addr("L1")] == num(37)
        if observer is not None:
            assert case.values[addr(inside)] == CIRC
            assert case.values[addr(outside)] == [None, num(71), CIRC, ["boolean", True]][tier]
        yield case
