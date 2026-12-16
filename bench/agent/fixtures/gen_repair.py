"""Generate the session B fixture: a distributor's FY2027 budget with one broken cross-sheet reference.

Costs!H8 (June contractor cost) lost its reference to Staffing!H8; the #REF! flows through Costs, PnL and
Summary. Only SUM, MAX and arithmetic are used. build(path, broken=True) writes the broken book; broken=False
writes the repaired reference book.
"""
import random
import sys

from openpyxl import Workbook
from openpyxl.styles import Font

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
COLS = "CDEFGHIJKLMN"
BROKEN_CELL = "H8"
GOOD = "=Staffing!H8*Inputs!$C$5"
BAD = "=Staffing!#REF!*Inputs!$C$5"


def build(path, broken=True, seed=20261216):
    rng = random.Random(seed)
    wb = Workbook()
    bold = Font(bold=True)
    money = "#,##0"
    pct = "0.0%"

    def header(ws, title, total=True):
        ws["A1"] = title
        ws["A1"].font = bold
        ws["A3"] = "Line"
        for c, m in zip(COLS, MONTHS):
            ws[c + "3"] = m + " 2027"
            ws[c + "3"].font = bold
        if total:
            ws["O3"] = "FY2027"
            ws["O3"].font = bold
        ws.column_dimensions["A"].width = 34

    def fill(ws, row, label, fn, fmt=money, total="sum"):
        ws["A%d" % row] = label
        for i, c in enumerate(COLS):
            ws["%s%d" % (c, row)] = fn(c, i)
            ws["%s%d" % (c, row)].number_format = fmt
        if total == "sum":
            ws["O%d" % row] = "=SUM(C%d:N%d)" % (row, row)
            ws["O%d" % row].number_format = fmt
        elif total:
            ws["O%d" % row] = total
            ws["O%d" % row].number_format = fmt

    inp = wb.active
    inp.title = "Inputs"
    inp["A1"] = "Northwind Regional Distribution - FY2027 budget inputs"
    inp["A1"].font = bold
    rows = [
        (4, "Permanent wage ($/hour)", 31.5), (5, "Contractor rate ($/hour)", 58.0), (6, "Benefits load on wages", 0.22),
        (7, "Cost of goods sold, % of sales", 0.615), (8, "Freight, % of sales", 0.042), (9, "Marketing, % of sales", 0.028),
        (10, "Income tax rate", 0.24), (11, "Hours per FTE per month", 160), (12, "Facilities lease ($/month)", 84000),
        (13, "IT and software ($/month)", 23500), (14, "Depreciation ($/month)", 41000),
    ]
    for r, t, v in rows:
        inp["A%d" % r], inp["C%d" % r] = t, v
        if isinstance(v, float) and v < 1:
            inp["C%d" % r].number_format = pct
    inp.column_dimensions["A"].width = 34

    st = wb.create_sheet("Staffing")
    header(st, "Staffing plan")
    base = {5: 42, 6: 26, 7: 14}
    season = [0.95, 0.95, 1.0, 1.0, 1.02, 1.04, 1.04, 1.05, 1.08, 1.12, 1.18, 1.2]
    names = {5: "Warehouse headcount", 6: "Driver headcount", 7: "Customer service headcount"}
    for r, b in base.items():
        fill(st, r, names[r], lambda c, i, b=b: round(b * season[i] + rng.uniform(-1, 1)), "0", "=AVERAGE(C%d:N%d)" % (r, r))
    fill(st, 8, "Contractor hours", lambda c, i: round(900 * season[i] + rng.uniform(-60, 60)), money)
    fill(st, 10, "Warehouse hours", lambda c, i: "=%s5*Inputs!$C$11" % c, money)
    fill(st, 11, "Driver hours", lambda c, i: "=%s6*Inputs!$C$11" % c, money)
    fill(st, 12, "Customer service hours", lambda c, i: "=%s7*Inputs!$C$11" % c, money)
    fill(st, 13, "Total permanent hours", lambda c, i: "=SUM(%s10:%s12)" % (c, c), money)
    fill(st, 15, "Warehouse wages", lambda c, i: "=%s10*Inputs!$C$4" % c)
    fill(st, 16, "Driver wages", lambda c, i: "=%s11*Inputs!$C$4*1.08" % c)
    fill(st, 17, "Customer service wages", lambda c, i: "=%s12*Inputs!$C$4*0.95" % c)
    fill(st, 18, "Total wages", lambda c, i: "=SUM(%s15:%s17)" % (c, c))
    fill(st, 19, "Benefits", lambda c, i: "=%s18*Inputs!$C$6" % c)
    fill(st, 20, "Total permanent staffing cost", lambda c, i: "=%s18+%s19" % (c, c))

    sa = wb.create_sheet("Sales")
    header(sa, "Sales plan")
    regions = ["North", "South", "East", "West"]
    base_units = [9200, 7800, 11000, 6400]
    base_price = [118.0, 124.5, 121.0, 129.0]
    for k, reg in enumerate(regions):
        fill(sa, 5 + k, reg + " units", lambda c, i, k=k: round(base_units[k] * season[i] * rng.uniform(0.97, 1.03)), money)
        fill(sa, 10 + k, reg + " price ($/unit)", lambda c, i, k=k: round(base_price[k] * (1 + 0.002 * i), 2), "#,##0.00", None)
        fill(sa, 15 + k, reg + " revenue", lambda c, i, k=k: "=%s%d*%s%d" % (c, 5 + k, c, 10 + k))
    fill(sa, 19, "Total revenue", lambda c, i: "=SUM(%s15:%s18)" % (c, c))

    co = wb.create_sheet("Costs")
    header(co, "Operating costs")
    fill(co, 5, "Cost of goods sold", lambda c, i: "=Sales!%s19*Inputs!$C$7" % c)
    fill(co, 6, "Freight", lambda c, i: "=Sales!%s19*Inputs!$C$8" % c)
    fill(co, 7, "Permanent staffing", lambda c, i: "=Staffing!%s20" % c)
    fill(co, 8, "Contractors", lambda c, i: "=Staffing!%s8*Inputs!$C$5" % c)
    if broken:
        co[BROKEN_CELL] = BAD
    fill(co, 9, "Marketing", lambda c, i: "=Sales!%s19*Inputs!$C$9" % c)
    fill(co, 10, "Facilities", lambda c, i: "=Inputs!$C$12")
    fill(co, 11, "IT and software", lambda c, i: "=Inputs!$C$13")
    fill(co, 12, "Total operating costs", lambda c, i: "=SUM(%s6:%s11)" % (c, c))
    fill(co, 13, "Total costs including COGS", lambda c, i: "=%s5+%s12" % (c, c))

    pl = wb.create_sheet("PnL")
    header(pl, "Profit and loss")
    fill(pl, 4, "Revenue", lambda c, i: "=Sales!%s19" % c)
    fill(pl, 5, "Cost of goods sold", lambda c, i: "=Costs!%s5" % c)
    fill(pl, 6, "Gross profit", lambda c, i: "=%s4-%s5" % (c, c))
    fill(pl, 7, "Gross margin", lambda c, i: "=%s6/%s4" % (c, c), pct, "=O6/O4")
    fill(pl, 8, "Operating costs", lambda c, i: "=Costs!%s12" % c)
    fill(pl, 9, "EBITDA", lambda c, i: "=%s6-%s8" % (c, c))
    fill(pl, 10, "Depreciation", lambda c, i: "=Inputs!$C$14")
    fill(pl, 11, "EBIT", lambda c, i: "=%s9-%s10" % (c, c))
    fill(pl, 12, "Income tax", lambda c, i: "=MAX(%s11,0)*Inputs!$C$10" % c)
    fill(pl, 13, "Net income", lambda c, i: "=%s11-%s12" % (c, c))
    fill(pl, 14, "EBITDA margin", lambda c, i: "=%s9/%s4" % (c, c), pct, "=O9/O4")

    su = wb.create_sheet("Summary", 0)
    su["A1"] = "Northwind Regional Distribution - FY2027 budget summary ($)"
    su["A1"].font = bold
    items = [
        (3, "FY revenue", "=PnL!O4", money), (4, "FY gross profit", "=PnL!O6", money), (5, "FY EBITDA", "=PnL!O9", money),
        (6, "FY EBITDA margin", "=PnL!O14", pct), (7, "FY net income", "=PnL!O13", money),
        (8, "Q4 EBITDA", "=SUM(PnL!L9:N9)", money), (9, "Peak month revenue", "=MAX(PnL!C4:N4)", money),
        (10, "FY contractor cost", "=Costs!O8", money), (11, "Total cost per revenue dollar", "=Costs!O13/PnL!O4", "0.000"),
    ]
    for r, t, f, fmt in items:
        su["A%d" % r], su["B%d" % r] = t, f
        su["B%d" % r].number_format = fmt
    su.column_dimensions["A"].width = 34
    wb.save(path)


if __name__ == "__main__":
    build(sys.argv[1], broken=(sys.argv[2:3] != ["good"]))
