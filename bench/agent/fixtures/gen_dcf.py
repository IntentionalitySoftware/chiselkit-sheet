"""Generate the DCF fixture used by sessions A (25 products) and D (270 products).

Halden Industrial Components, $ thousands, 2026 base year and 2027-2033 forecast. Raw-material cost is an index
that compounds from yearly inflation inputs, and the 2028 inflation input is the seeded cause of the 2028
gross-margin decline. Only SUM, MAX and arithmetic are used so Excel, LibreOffice and Sheet agree.
"""
import random
import sys

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.workbook.defined_name import DefinedName

YEARS = list(range(2026, 2034))
COLS = "CDEFGHIJ"
FIRST = 5

FAMILIES = ["Bearings", "Gearing", "Seals", "Fasteners", "Housings", "Shafts"]
NOUNS = ["Bearing", "Gear", "Seal", "Fastener", "Housing", "Shaft", "Coupling", "Bushing", "Flange", "Sprocket"]


def build(path, n_products, seed):
    rng = random.Random(seed)
    last = FIRST + n_products - 1
    wb = Workbook()
    bold = Font(bold=True)
    pct = "0.0%"
    money = "#,##0"

    # ---- Assumptions
    a = wb.active
    a.title = "Assumptions"
    a["A1"] = "Halden Industrial Components - DCF assumptions ($ thousands unless noted)"
    a["A1"].font = bold
    a["A3"], a["B3"] = "Item", "Unit"
    for c, y in zip(COLS, YEARS):
        a[c + "3"] = y
        a[c + "3"].font = bold
    rows = {
        5: ("Raw material cost index (2026 = 100)", "index"),
        6: ("Raw material inflation", "% y/y"),
        7: ("Labor cost index (2026 = 100)", "index"),
        8: ("Labor inflation", "% y/y"),
        9: ("Freight cost index (2026 = 100)", "index"),
        10: ("Freight inflation", "% y/y"),
        11: ("Price growth", "% y/y"),
        12: ("Volume growth adjustment", "% y/y"),
        13: ("SG&A", "% of revenue"),
        14: ("R&D", "% of revenue"),
        15: ("Depreciation and amortization", "% of revenue"),
        16: ("Capital expenditure", "% of revenue"),
        17: ("Net working capital", "% of revenue"),
    }
    for r, (label, unit) in rows.items():
        a["A%d" % r], a["B%d" % r] = label, unit
    inflation = {
        6: [None, 0.030, 0.160, 0.020, 0.025, 0.025, 0.020, 0.020],
        8: [None, 0.035, 0.035, 0.035, 0.035, 0.035, 0.035, 0.035],
        10: [None, 0.020, 0.030, 0.020, 0.020, 0.020, 0.020, 0.020],
        11: [None, 0.025, 0.025, 0.025, 0.025, 0.025, 0.025, 0.025],
        12: [None, 0.005, 0.005, 0.005, 0.005, 0.005, 0.005, 0.005],
        13: [0.140, 0.140, 0.155, 0.140, 0.140, 0.140, 0.140, 0.140],
        14: [0.030] * 8,
        15: [0.040] * 8,
        16: [0.050] * 8,
        17: [0.120] * 8,
    }
    for r, vals in inflation.items():
        for c, v in zip(COLS, vals):
            if v is not None:
                a["%s%d" % (c, r)] = v
                a["%s%d" % (c, r)].number_format = pct
    for idx_row, g_row in ((5, 6), (7, 8), (9, 10)):
        a["C%d" % idx_row] = 100
        for prev, c in zip(COLS, COLS[1:]):
            a["%s%d" % (c, idx_row)] = "=%s%d*(1+%s%d)" % (prev, idx_row, c, g_row)
            a["%s%d" % (c, idx_row)].number_format = "0.0"
    a["A19"] = "Valuation"
    a["A19"].font = bold
    scale = n_products / 25.0
    val = [
        (20, "Tax rate", "% of EBIT", 0.25, pct, "TaxRate"),
        (21, "WACC", "%", 0.095, pct, "WACC"),
        (22, "Terminal growth", "%", 0.025, pct, "TermGrowth"),
        (23, "Net debt", "$ thousands", round(60000 * scale), money, "NetDebt"),
        (24, "Diluted shares", "thousands", round(40000 * scale), money, "Shares"),
    ]
    for r, label, unit, v, fmt, name in val:
        a["A%d" % r], a["B%d" % r], a["C%d" % r] = label, unit, v
        a["C%d" % r].number_format = fmt
        wb.defined_names[name] = DefinedName(name, attr_text="Assumptions!$C$%d" % r)
    a.column_dimensions["A"].width = 38

    # ---- Products
    p = wb.create_sheet("Products")
    p["A1"] = "Product master: 2026 base volumes and unit economics"
    p["A1"].font = bold
    heads = ["ID", "Product", "Family", "Units 2026", "Price 2026 ($/unit)", "Raw material ($/unit)",
             "Labor ($/unit)", "Freight ($/unit)", "Volume growth", "Price drift"]
    for i, h in enumerate(heads):
        p.cell(row=3, column=i + 1, value=h).font = bold
    for k in range(n_products):
        r = FIRST + k
        price = round(rng.uniform(60, 900), 2)
        p["A%d" % r] = "P%03d" % (k + 1)
        p["B%d" % r] = "%s %d" % (rng.choice(NOUNS), 100 + 10 * rng.randrange(80))
        p["C%d" % r] = rng.choice(FAMILIES)
        p["D%d" % r] = rng.randrange(8000, 60000, 100)
        p["E%d" % r] = price
        p["F%d" % r] = round(price * rng.uniform(0.34, 0.42), 2)
        p["G%d" % r] = round(price * rng.uniform(0.17, 0.22), 2)
        p["H%d" % r] = round(price * rng.uniform(0.04, 0.06), 2)
        p["I%d" % r] = round(rng.uniform(0.01, 0.06), 4)
        p["J%d" % r] = round(rng.uniform(-0.005, 0.005), 4)
        p["I%d" % r].number_format = pct
        p["J%d" % r].number_format = pct
    p.column_dimensions["B"].width = 20

    # ---- calc sheets, one row per product
    def calc_sheet(name, title, cell_formula):
        ws = wb.create_sheet(name)
        ws["A1"] = title
        ws["A1"].font = bold
        ws["A3"], ws["B3"] = "ID", "Product"
        for c, y in zip(COLS, YEARS):
            ws[c + "3"] = y
            ws[c + "3"].font = bold
        for k in range(n_products):
            r = FIRST + k
            ws["A%d" % r] = "P%03d" % (k + 1)
            for i, c in enumerate(COLS):
                prev = COLS[i - 1] if i else None
                ws["%s%d" % (c, r)] = cell_formula(c, prev, r)
                ws["%s%d" % (c, r)].number_format = money if name not in ("Price",) else "#,##0.00"
        ws.column_dimensions["A"].width = 8
        return ws

    calc_sheet("Units", "Units sold", lambda c, prev, r: "=Products!D%d" % r if prev is None else
               "=%s%d*(1+Products!$I%d+Assumptions!%s$12)" % (prev, r, r, c))
    calc_sheet("Price", "Net price per unit ($)", lambda c, prev, r: "=Products!E%d" % r if prev is None else
               "=%s%d*(1+Assumptions!%s$11+Products!$J%d)" % (prev, r, c, r))
    calc_sheet("Revenue", "Revenue ($ thousands)", lambda c, prev, r: "=Units!%s%d*Price!%s%d/1000" % (c, r, c, r))
    calc_sheet("RMCost", "Raw material cost ($ thousands)",
               lambda c, prev, r: "=Units!%s%d*Products!$F%d*Assumptions!%s$5/100/1000" % (c, r, r, c))
    calc_sheet("Labor", "Direct labor cost ($ thousands)",
               lambda c, prev, r: "=Units!%s%d*Products!$G%d*Assumptions!%s$7/100/1000" % (c, r, r, c))
    calc_sheet("Freight", "Freight and logistics cost ($ thousands)",
               lambda c, prev, r: "=Units!%s%d*Products!$H%d*Assumptions!%s$9/100/1000" % (c, r, r, c))

    # ---- Model
    m = wb.create_sheet("Model")
    m["A1"] = "Income statement and free cash flow ($ thousands)"
    m["A1"].font = bold
    m["A3"] = "Line"
    for c, y in zip(COLS, YEARS):
        m[c + "3"] = y
        m[c + "3"].font = bold
    labels = {
        4: "Revenue", 5: "Raw materials", 6: "Direct labor", 7: "Freight and logistics", 8: "Total COGS",
        9: "Gross profit", 10: "Gross margin", 11: "SG&A", 12: "R&D", 13: "EBITDA", 14: "EBITDA margin",
        15: "Depreciation and amortization", 16: "EBIT", 17: "Taxes on EBIT", 18: "NOPAT", 19: "Plus: D&A",
        20: "Less: capital expenditure", 21: "Net working capital", 22: "Change in net working capital",
        23: "Unlevered free cash flow",
    }
    for r, t in labels.items():
        m["A%d" % r] = t
    sums = {4: "Revenue", 5: "RMCost", 6: "Labor", 7: "Freight"}
    for i, c in enumerate(COLS):
        prev = COLS[i - 1] if i else None
        for r, sheet in sums.items():
            m["%s%d" % (c, r)] = "=SUM(%s!%s%d:%s%d)" % (sheet, c, FIRST, c, last)
        m["%s8" % c] = "=SUM(%s5:%s7)" % (c, c)
        m["%s9" % c] = "=%s4-%s8" % (c, c)
        m["%s10" % c] = "=%s9/%s4" % (c, c)
        m["%s11" % c] = "=%s4*Assumptions!%s$13" % (c, c)
        m["%s12" % c] = "=%s4*Assumptions!%s$14" % (c, c)
        m["%s13" % c] = "=%s9-%s11-%s12" % (c, c, c)
        m["%s14" % c] = "=%s13/%s4" % (c, c)
        m["%s15" % c] = "=%s4*Assumptions!%s$15" % (c, c)
        m["%s16" % c] = "=%s13-%s15" % (c, c)
        m["%s21" % c] = "=%s4*Assumptions!%s$17" % (c, c)
        if prev:
            m["%s17" % c] = "=MAX(%s16,0)*TaxRate" % c
            m["%s18" % c] = "=%s16-%s17" % (c, c)
            m["%s19" % c] = "=%s15" % c
            m["%s20" % c] = "=%s4*Assumptions!%s$16" % (c, c)
            m["%s22" % c] = "=%s21-%s21" % (c, prev)
            m["%s23" % c] = "=%s18+%s19-%s20-%s22" % (c, c, c, c)
        for r in range(4, 24):
            cell = m["%s%d" % (c, r)]
            cell.number_format = pct if r in (10, 14) else money
    m.column_dimensions["A"].width = 32

    # ---- Valuation
    v = wb.create_sheet("Valuation")
    v["A1"] = "Discounted cash flow ($ thousands)"
    v["A1"].font = bold
    v["A3"] = "Line"
    for c, y in zip(COLS, YEARS):
        v[c + "3"] = y
        v[c + "3"].font = bold
    for r, t in {4: "Unlevered free cash flow", 5: "Years from 2026", 6: "Discount factor", 7: "Present value of FCF"}.items():
        v["A%d" % r] = t
    for c in COLS[1:]:
        v["%s4" % c] = "=Model!%s23" % c
        v["%s5" % c] = "=%s3-$C$3" % c
        v["%s6" % c] = "=1/(1+WACC)^%s5" % c
        v["%s7" % c] = "=%s4*%s6" % (c, c)
        for r, fmt in ((4, money), (5, "0"), (6, "0.0000"), (7, money)):
            v["%s%d" % (c, r)].number_format = fmt
    lines = [
        (9, "Sum of PV of FCF 2027-2033", "=SUM(D7:J7)"),
        (10, "Terminal value at 2033", "=J4*(1+TermGrowth)/(WACC-TermGrowth)"),
        (11, "PV of terminal value", "=C10*J6"),
        (12, "Enterprise value", "=C9+C11"),
        (13, "Less: net debt", "=NetDebt"),
        (14, "Equity value", "=C12-C13"),
        (15, "Diluted shares (thousands)", "=Shares"),
        (16, "Equity value per share ($)", "=C14/C15"),
        (17, "Terminal value share of EV", "=C11/C12"),
    ]
    for r, t, f in lines:
        v["A%d" % r] = t
        v["C%d" % r] = f
        v["C%d" % r].number_format = pct if r == 17 else ("#,##0.00" if r == 16 else money)
    v.column_dimensions["A"].width = 32

    # ---- Summary
    s = wb.create_sheet("Summary", 0)
    s["A1"] = "Halden Industrial Components - valuation summary ($ thousands)"
    s["A1"].font = bold
    summary = [
        (3, "Enterprise value", "=Valuation!C12", money),
        (4, "Equity value", "=Valuation!C14", money),
        (5, "Equity value per share ($)", "=Valuation!C16", "#,##0.00"),
        (6, "Revenue 2028", "=Model!E4", money),
        (7, "Gross margin 2027", "=Model!D10", pct),
        (8, "Gross margin 2028", "=Model!E10", pct),
        (9, "Gross margin 2029", "=Model!F10", pct),
        (10, "EBITDA 2028", "=Model!E13", money),
        (11, "EBITDA margin 2028", "=Model!E14", pct),
        (12, "Unlevered FCF 2033", "=Model!J23", money),
    ]
    for r, t, f, fmt in summary:
        s["A%d" % r] = t
        s["B%d" % r] = f
        s["B%d" % r].number_format = fmt
    s.column_dimensions["A"].width = 32
    wb.save(path)


if __name__ == "__main__":
    out, n, seed = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    build(out, n, seed)
