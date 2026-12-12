"""Authored business layouts and their semantic keys. No engine or layout detector."""

import random
from itertools import groupby

from fixtures import letters


class Book:
    def __init__(self, seed, family):
        self.rng = rng = random.Random(f"M4-detection/{seed}/{family}")
        self.r, self.c = rng.randint(3, 18), rng.randint(2, 12)
        self.data, self.controls, self.summary = rng.sample(range(11, 900), 3)
        tabs = [[self.data, rng.choice(["Québec – Ops", "O'Brien Forecast", "配送 2028"])],
                [self.controls, "Plan Inputs"], [self.summary, "Board’s view"]]
        rng.shuffle(tabs)
        self.sheets = [[1, "Sheet1"], *tabs]
        self.expect = {"s": self.sheets, "n": [], "p": [], "k": [], "t": [], "f": []}
        self.cells = {}
        self.groups = {}
        self.targets = {}
        self.drivers = []
        for i, name in enumerate(("BaseLoad", "FeeRate", "UnitCost")):
            row, col = self.r + 3*i, self.c + i
            self.named(self.controls, row, col, name, rng.randint(5, 40))
            self.drivers.append((self.controls, row, col))
        self.put(self.summary, self.r, self.c, "Budget at risk")
        self.put(self.summary, self.r, self.c+1, "=BaseLoad*UnitCost+FeeRate")
        self.entry("k", "Budget at risk", self.summary, self.r, self.c+1)

    def put(self, sheet, row, col, raw, group=None):
        at = sheet, row, col
        assert at not in self.cells
        self.cells[at] = str(raw)
        if group:
            self.groups[at] = group

    def named(self, sheet, row, col, name, value):
        self.put(sheet, row, col, value)
        tab = dict(self.sheets)[sheet].replace("'", "''")
        self.expect["n"].append([name, f"'{tab}'!${letters(col)}${row}"])
        self.targets[name] = (sheet, row, col)
        self.entry("p", name, sheet, row, col)

    def entry(self, kind, label, sheet, row, col):
        self.expect[kind].append([label, sheet, row, col])

    def table(self, row, col, headers, depth):
        for i, raw in enumerate(headers):
            if raw != "":
                self.put(self.data, row, col+i, raw)
        self.expect["t"].append([self.data, row, col, row+depth, headers])

    def book(self):
        return {"sheets": self.sheets, "names": self.expect["n"],
                "cells": [[*at, raw] for at, raw in self.cells.items()]}

    def templates(self):
        """One feasible tiling for dry size checks; not the required tiling of a hole."""
        runs = {}
        for (sheet, row, col), group in self.groups.items():
            runs.setdefault((sheet, row, group), []).append(col)
        spans = {}
        for (sheet, row, group), cols in runs.items():
            for _, block in groupby(enumerate(sorted(cols)), lambda p: p[1]-p[0]):
                cc = [c for _, c in block]
                spans.setdefault((sheet, group, cc[0], cc[-1]), []).append(row)
        for (sheet, group, left, right), rows in spans.items():
            for _, block in groupby(enumerate(sorted(rows)), lambda p: p[1]-p[0]):
                rr = [r for _, r in block]
                assert rr[0] != rr[-1] or left != right, group
                self.expect["f"].append([sheet, rr[0], left, rr[-1], right,
                                         self.cells[sheet, rr[0], left]])


def orders(b, header, *, title=False, clocked=False, overridden=False, depth=None):
    """Each row is an invoice, never an individual assumption or KPI."""
    s, r, c = b.data, b.r, b.c
    n = depth or b.rng.randint(5, 9)
    if title:
        b.put(s, r-1, c, b.rng.choice(["Atlantic dispatch register", "Consignment report"]))
    b.table(r, c, header, n)
    for i in range(1, n+1):
        b.put(s, r+i, c, f"INV-{2380+i}")
        b.put(s, r+i, c+1, b.rng.randint(1, 30))
        qty = f"{letters(c+1)}{r+i}"
        if overridden and i > 2:
            raw, group = f"={qty}*UnitCost+{i}", None
        else:
            raw, group = f"={qty}*UnitCost", "invoice charges"
        b.put(s, r+i, c+2, raw, group)
        if clocked:
            b.put(s, r+i, c+3, 2028)


def formula_header(b):
    # t uses authored header spellings, not a volatile display value.
    orders(b, ["Consignment", "Pallets", "Charge", '="FY "&2028'], clocked=True)


def formula_header_budget(b):
    orders(b, ["Consignment", "Pallets", "Charge", '="FY "&2028'], clocked=True,
           depth=b.rng.randint(90, 160))


def blank_header(b):
    # Exactly one untitled column: its authored spelling ("") is a unique t key.
    orders(b, ["Consignment", "", "Charge"])


def multirow_header(b):
    # The upper tier is a merged-style caption (only its first cell is authored).
    # The lower tier contains the complete unique field names.
    orders(b, ["Consignment", "Pallets", "Charge"], title=True)


def ledger_vote(b):
    orders(b, ["Consignment", "Pallets", "Invoiced charge"], overridden=True)


def statement_vote(b):
    """A financial statement retains Opening assumptions and Closing results
    even when the same revaluation formula applies to every account."""
    s, r, c = b.data, b.r, b.c
    accounts = ["Cash", "Trade receivables", "Investments", "Land", "Equipment"]
    b.rng.shuffle(accounts)
    b.table(r, c, ["Account", "Opening", "Closing"], len(accounts))
    for i, account in enumerate(accounts, 1):
        b.put(s, r+i, c, account)
        b.put(s, r+i, c+1, b.rng.randint(2, 40))
        b.put(s, r+i, c+2, f"={letters(c+1)}{r+i}*FeeRate", "restatement")
        b.entry("p", account+" / Opening", s, r+i, c+1)
        b.entry("k", account+" / Closing", s, r+i, c+2)


def multi_gap_totals(b):
    """Two to four blank rows separate the balance lines from the statement total."""
    s, r, c = b.data, b.r, b.c
    total = r+b.rng.randint(5, 7)
    b.table(r, c, ["Account", "Opening", "Closing"], total-r)
    for i, (label, formula) in enumerate([("Cash", "=BaseLoad"), ("Inventory", "=UnitCost")], 1):
        b.put(s, r+i, c, label)
        b.put(s, r+i, c+1, i*81)
        b.put(s, r+i, c+2, formula)
        b.entry("p", label+" / Opening", s, r+i, c+1)
        b.entry("k", label+" / Closing", s, r+i, c+2)
    b.put(s, total, c, "Total assets")
    for j, head in enumerate(["Opening", "Closing"], 1):
        col = letters(c+j)
        b.put(s, total, c+j, f"=SUM({col}{r+1}:{col}{r+2})", "statement total")
        b.entry("k", "Total assets / "+head, s, total, c+j)


def touching_tables(b):
    """Two ledgers meet at a diagonal corner, not a shared field or data row."""
    s, r, c = b.data, b.r, b.c
    n = b.rng.randint(2, 5)
    for row, col, pair, prefix in [(r, c, ["Receipt", "Volume"], "RC"),
                                    (r+n+1, c+2, ["Refund", "Amount"], "RF")]:
        b.table(row, col, pair, n)
        for i in range(1, n+1):
            b.put(s, row+i, col, f"{prefix}-{i}")
            b.put(s, row+i, col+1, i*8)


def side_by_side(b):
    """Side-by-side receipt and refund registers each have their own title,
    independent record keys and distinct record count."""
    s, r, c = b.data, b.r, b.c
    n = b.rng.randint(2, 4)
    for col, size, pair, title in [(c, n+4, ["Receipt", "Received"], "Receipts"),
                                   (c+2, n, ["Refund", "Returned"], "Refunds")]:
        b.put(s, r-1, col, title)
        b.table(r, col, pair, size)
        for i in range(1, size+1):
            b.put(s, r+i, col, f"{title}-{i}")
            b.put(s, r+i, col+1, i*37)


def transposed_statement(b):
    """Periods run down, accounts across. Labels follow the wire's row / column
    convention in the physical (transposed) layout; no new table orientation."""
    s, r, c = b.data, b.r, b.c
    accounts = ["Cash", "Receivables", "Inventory"]
    b.rng.shuffle(accounts)
    b.table(r, c, ["Balance", *accounts], 2)
    for i, head in enumerate(["Opening", "Closing"], 1):
        b.put(s, r+i, c, head)
        for j, account in enumerate(accounts, 1):
            if i == 1:
                b.put(s, r+i, c+j, b.rng.randint(3, 90))
            else:
                b.put(s, r+i, c+j, f"={letters(c+j)}{r+1}*FeeRate", "closing")
            b.entry("p" if i == 1 else "k", head+" / "+account, s, r+i, c+j)


def sparse_inputs(b):
    # These are never inferred by proximity: explicit singleton schema names
    # make every driver independently writable. Far cells do not imply a table.
    for i, name in enumerate(["DockFee", "StormLevy", "StorageRent", "Cartage"]):
        b.named(b.data, b.r+10000*i, b.c+121*i, name, b.rng.randint(2, 21))


def big_ledger(b, wide):
    s, r, c = b.data, b.r, b.c
    width = b.rng.randint(68, 82) if wide else 3
    depth = 10000//width+2
    headers = ["Shipment", *[f"Dock {i:02d}" for i in range(1, width)]]
    b.table(r, c, headers, depth)
    for i in range(1, depth+1):
        b.put(s, r+i, c, f"Load-{1740+i}")
        for j in range(1, width):
            b.put(s, r+i, c+j, b.rng.randint(4, 2000))


def spill_ledger(b):
    """Two spilling series supply all record rows of a two-column register.
    Children count toward its data extent, never as authored templates or KPIs."""
    s, r, c = b.data, b.r, b.c
    n = b.rng.randint(5, 13)
    b.table(r, c, ["Shipment number", "Planned pallets"], n)
    b.put(s, r+1, c, f"=SEQUENCE({n},1,4001,1)")
    b.put(s, r+1, c+1, f"=SEQUENCE({n},1,12,3)")


def template_hole(b, penultimate=False, ring=False):
    """Sensitivity grid with a negotiated quote punched into the copied grid.
    Cells on each side of the hole belong to the same translated formula;
    there is deliberately NO canonical partition into rectangles."""
    s, r, c = b.data, b.r, b.c
    width, height = (3, 3) if ring else (b.rng.randint(6, 12), b.rng.randint(5, 10))
    b.table(r, c, ["Load", *[f"{j}.00" for j in range(1, width+1)]], height)
    hole = (2, 2) if ring else (
        height-1 if penultimate else b.rng.randint(2, height-1), b.rng.randint(3, width-2))
    for i in range(1, height+1):
        b.put(s, r+i, c, i+3)
        for j in range(1, width+1):
            if (i, j) == hole:
                b.put(s, r+i, c+j, 731)
            else:
                b.put(s, r+i, c+j, f"=${letters(c)}{r+i}*{letters(c+j)}${r}", "sensitivity")
    if ring:
        for i, j, end_i, end_j in ((1, 1, 1, 2), (1, 3, 2, 3), (2, 1, 3, 1), (3, 2, 3, 3)):
            b.expect["f"].append([s, r+i, c+j, r+end_i, c+end_j, b.cells[s, r+i, c+j]])


FAMILIES = {fn.__name__: fn for fn in (
    formula_header, formula_header_budget, blank_header, multirow_header, ledger_vote, statement_vote,
    multi_gap_totals, touching_tables, side_by_side, transposed_statement,
    sparse_inputs, spill_ledger, template_hole)}
FAMILIES.update(wide_ledger=lambda b: big_ledger(b, True),
                long_ledger=lambda b: big_ledger(b, False),
                penultimate_override=lambda b: template_hole(b, penultimate=True),
                centre_quote=lambda b: template_hole(b, ring=True))


def freight_history(b):
    # The operational cases live alongside a populated historical rate ledger.
    # It contributes one independently labelled table, not 10,000 scalar keys.
    s, r, c = 1, b.rng.randint(2, 9), b.rng.randint(2, 8)
    headers = ["Waybill", "Units", "Kilometres", "Quoted cents", "Billed cents"]
    depth = b.rng.randint(2000, 2010)
    b.expect["t"].append([s, r, c, r+depth, headers])
    for j, name in enumerate(headers):
        b.put(s, r, c+j, name)
    for i in range(1, depth+1):
        units, km = b.rng.randint(1, 91), b.rng.randint(10, 5000)
        cents = 9*units+3*km
        for j, raw in enumerate([f"FRT-{1326+i}", units, km, cents, cents+b.rng.randint(-8, 9)]):
            b.put(s, r+i, c+j, raw)


def make(seed, family, small=False):
    b = Book(seed, family)
    FAMILIES[family](b)
    if not small and len(b.cells) < 10000:
        freight_history(b)
    assert small or len(b.cells) >= 10000
    if not b.expect["f"]:
        b.templates()
    return b
