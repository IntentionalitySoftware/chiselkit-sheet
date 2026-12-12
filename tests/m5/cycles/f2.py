"""CHIS-85 F2 (David 2026-12-12): Excel's executed-loop rule, M9 §7.

Excel's values are authored here, independently of any candidate and of pristine
IronCalc: the referee's cut copy must reproduce them before anything is graded.
"""

from corpus import at, book
from rules import CIRC, SHEET, addr, num

TRUE, FALSE = ["boolean", True], ["boolean", False]


def text(s):
    return ["text", s]


# 29b43a2: switch-gated (A2<->A3) and mutually exclusive (B1<->B2) SCCs, and an acyclic twin.
GATED = {"A1": "No", "A2": '=IF(A1="Yes",A3*0.1,0)', "A3": "=(1000-A2)/10", "A4": "=A3*2",
         "B1": '=IF(A1="Yes",5,B2+1)', "B2": '=IF(A1="Yes",B1*2,3)',
         "C2": '=IF(A1="Yes",7,0)', "C3": "=(1000-C2)/10"}
GATED_GROUPS = [("A2", "A3"), ("B1", "B2")]
GATED_NO = {"A2": num(0), "A3": num(100), "A4": num(200), "B1": num(4), "B2": num(3),
            "C2": num(0), "C3": num(100)}
GATED_YES = {"A2": CIRC, "A3": CIRC, "A4": CIRC, "B1": num(5), "B2": num(10),
             "C2": num(7), "C3": num((1000 - 7) / 10)}

# Damodaran Ginzu shape: options dilution through value per share (F30->F71->F33->F30) and
# synthetic rating <-> cost of debt <-> capitalised leases (F11->F13->F15->F16->F11/F13).
# Constants are binary-exact so the active arms give F33 = 377140217 and F71 = 377.140217.
GINZU = {
    "F2": "No", "F3": "No", "F4": "40000000", "F5": "0.25", "F6": "0.03125", "F10": "0.0625",
    "F11": "=F12/F13", "F12": "1000000", "F13": '=IF(F3="Yes",F14+F15,F10)', "F14": "0.03",
    "F15": "=IF(F16>8,0.01,IF(F16>4,0.02,0.04))", "F16": "=(F4+F12)/(F17+F11*F13)",
    "F17": "2000000", "F20": "=F21*F22+(1-F21)*F13*(1-F5)", "F21": "0.75", "F22": "0.109375",
    "F25": "=F4*(1-F5)*(1+F6)/(F20-F6)", "F26": "18140217", "F27": "=F25+F26-F11-F28",
    "F28": "120000000", "F30": '=IF(F2="Yes",F31*MAX(F71-F32,0),0)', "F31": "5000",
    "F32": "250", "F33": "=F27-F30", "F34": "1000000", "F71": "=F33/F34",
    "G71": "=IFERROR(F71,-1)",
}
GINZU_GROUPS = [("F11", "F13", "F15", "F16"), ("F30", "F33", "F71")]
GINZU_OPTIONS = {"F30", "F33", "F71"}
GINZU_RATING = {"F11", "F13", "F15", "F16"}

# Simple Ginzu shape: a 3-cell mutually exclusive margin group (B5->B6->B7->B5, never all
# taken under one switch value) and options dilution through 'Valuation output'!B33.
SIMPLE = {
    "B1": "No", "B2": "No", "B5": '=IF(B2="Yes",B6+0.01,0.125)', "B6": '=IF(B2="Yes",0.1,B7*0.5)',
    "B7": '=IF(B2="Yes",B5,0.25)', "B10": "1000000000", "B12": "0.25", "B13": "0.125",
    "B20": "=B10*B5*(1-B12)*(1-B7)/(B13-B6*0.5)", "B22": "4216000", "B23": "410432000",
    "B25": '=IF(B1="Yes",B26*MAX(B33-B27,0),0)', "B26": "1000000", "B27": "5",
    "B30": "=B20+B22-B23-B25", "B31": "100000000", "B33": "=B30/B31", "C33": "=IFERROR(B33,-1)",
}
SIMPLE_GROUPS = [("B25", "B30", "B33"), ("B5", "B6", "B7")]
SIMPLE_OPTIONS = {"B25", "B30", "B33"}

# IFS, SWITCH and CHOOSE arms, and a member's own catcher (the pin wins over it, as in M5).
SELECTORS = {"A1": "No", "B1": '=IFS(A1="Yes",B2,TRUE,3)', "B2": "=B1+1",
             "C1": '=SWITCH(A1,"Yes",C2,4)', "C2": "=C1*2",
             "D1": '=CHOOSE(IF(A1="Yes",1,2),D2,5)', "D2": "=D1+1",
             "E1": '=IFERROR(IF(A1="Yes",E2,0),5)', "E2": "=E1+1", "E3": "=IFERROR(E2,9)"}
SELECTOR_GROUPS = [("B1", "B2"), ("C1", "C2"), ("D1", "D2"), ("E1", "E2")]
SELECTORS_NO = {"B1": num(3), "B2": num(4), "C1": num(4), "C2": num(8), "D1": num(5),
                "D2": num(6), "E1": num(0), "E2": num(1), "E3": num(1)}
SELECTOR_PINS = {"B1", "B2", "C1", "C2", "D1", "D2", "E1", "E2"}
SELECTORS_YES = {**{a: CIRC for a in SELECTOR_PINS}, "E3": num(9)}


def mentions():
    """9c4f6db: inactive arms and metadata reads of the formula's own cell are not value reads."""
    for ref in ("B1", "A1"):
        own = ref == "A1"
        for formula, want in (
            (f'=CHOOSE(2,{ref},"live")', text("live")),
            (f'=CELL("col",{ref}:C1)', num(1 if own else 2)),
            (f"=FORMULATEXT({ref})", text("=FORMULATEXT(A1)" if own else "=1")),
            (f'=CELL("row",{ref})', num(1)),
            (f"=ROW({ref})+COLUMN({ref})", num(2 if own else 3)),
            (f"=ISREF({ref})", TRUE),
            (f"=LET(x,{ref},ROW(x))", num(1)),
            (f"=IF(FALSE,{ref},7)", num(7)),
            (f"=IFERROR(5,{ref})", num(5)),
            (f"=COLUMN(OFFSET({ref},0,1))", num(2 if own else 3)),
        ):
            yield formula, want, set(), {"C2": want}
    # Value reads of the own cell are live loops; the pin wins over the cell's own catcher.
    for formula in ('=CELL("contents",A1)', "=IF(TRUE,A1,7)", "=IFERROR(A1,42)",
                    "=CHOOSE(1,A1,7)", "=SUM(A1:B1)"):
        yield formula, CIRC, {"A1"}, {"C2": num(42)}


def mention_cases(stock):
    for formula, want, pins, observed in mentions():
        writes = at({"A1": formula, "B1": "=1", "C2": "=IFERROR(A1,42)"})
        case, closed = book(stock, f"F2/mention/{formula}", [SHEET], [writes], tier=3)
        assert closed == {addr(a) for a in pins}, (formula, closed)
        assert case.values[addr("A1")] == want, (formula, case.values[addr("A1")], want)
        for a, v in observed.items():
            assert case.values[addr(a)] == v, (formula, a, case.values[addr(a)])
        yield case
    # M5's own examples under the amended rule: a dormant self-reference is 7 and a
    # catcher outside it sees 7, not 42 (M5 "What counts as circular", superseded).
    case, closed = book(stock, "F2/m5-example", [SHEET],
                        [at({"A1": "=IF(FALSE,A1,7)", "B1": "=IFERROR(A1,42)"})], tier=1)
    assert closed == set() and case.groups == [(addr("A1"),)]
    assert case.values[addr("A1")] == num(7) and case.values[addr("B1")] == num(7)
    yield case


def journal(stock, label, history, states, groups, *, tier):
    """One case per committed prefix; each prefix's pins and Excel values are asserted."""
    out = []
    for i, (pins, values) in enumerate(states):
        case, closed = book(stock, f"F2/{label}/tx{i + 1}", [SHEET],
                            [at(h) for h in history[:i + 1]], tier=tier)
        assert closed == {addr(a) for a in pins}, (label, i + 1, sorted(closed))
        assert case.groups == sorted(tuple(sorted(addr(a) for a in g)) for g in groups[i]), (label, i + 1)
        for a, want in values.items():
            assert case.values.get(addr(a), ["blank"]) == want, (label, i + 1, a, case.values.get(addr(a)))
        out.append(case)
    return out


def journals(stock):
    """Each history turns a dormant loop live and back again; run.py also restores and replays it."""
    gated = journal(stock, "switch-gated", [GATED, {"A1": "Yes"}, {"A1": "No"}, {"A2": "=0"}], [
        (set(), GATED_NO), ({"A2", "A3"}, GATED_YES), (set(), GATED_NO),
        (set(), {**GATED_NO, "A2": num(0)}),
    ], [GATED_GROUPS, GATED_GROUPS, GATED_GROUPS, GATED_GROUPS[1:]], tier=0)
    headline = num(377.140217)
    ginzu = journal(stock, "ginzu", [GINZU, {"F2": "Yes"}, {"F2": "No", "F3": "Yes"}, {"F3": "No"}], [
        (set(), {"F71": headline, "F33": num(377140217), "G71": headline, "F13": num(0.0625)}),
        (GINZU_OPTIONS, {"F71": CIRC, "F30": CIRC, "F33": CIRC, "G71": num(-1),
                         "F27": num(377140217)}),
        (GINZU_RATING, {"F13": CIRC, "F20": CIRC, "F71": CIRC, "G71": num(-1), "F30": num(0)}),
        (set(), {"F71": headline, "G71": headline}),
    ], [GINZU_GROUPS] * 4, tier=1)
    value = num(7.18784)
    simple = journal(stock, "simple-ginzu", [SIMPLE, {"B2": "Yes"}, {"B1": "Yes"}, {"B1": "No", "B2": "No"}], [
        (set(), {"B33": value, "C33": value, "B5": num(0.125), "B6": num(0.125), "B7": num(0.25)}),
        (set(), {"B5": num(0.1 + 0.01), "B6": num(0.1), "B7": num(0.1 + 0.01)}),
        (SIMPLE_OPTIONS, {"B33": CIRC, "B25": CIRC, "C33": num(-1), "B5": num(0.1 + 0.01)}),
        (set(), {"B33": value, "C33": value}),
    ], [SIMPLE_GROUPS] * 4, tier=1)
    selectors = journal(stock, "selectors", [SELECTORS, {"A1": "Yes"}, {"A1": "No"}], [
        (set(), SELECTORS_NO), (SELECTOR_PINS, SELECTORS_YES), (set(), SELECTORS_NO),
    ], [SELECTOR_GROUPS] * 3, tier=3)
    return [gated, ginzu, simple, selectors]


def cases(stock):
    """Every F2 fixture: the journals' prefixes plus the inactive/metadata mentions."""
    histories = journals(stock)
    return [c for h in histories for c in h] + list(mention_cases(stock)), histories
