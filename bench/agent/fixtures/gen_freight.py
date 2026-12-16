"""Generate the session G fixture: Meridian Freight's FY2027 shipment-cost model, sized near the Sheet engine's published limits
(100,000 populated cells, 25,000 formula cells, 4 MiB import).

Shipments is the data: one row per shipment (9 input columns, month-ordered) with 3 formulas each. The seeded cause of the
September cost-per-tonne jump is the fuel surcharge for September (Rates!C13, 24% against 8.5% to 11.5% in other months).
Only SUM, SUMIFS, COUNTIF, INDEX, MATCH, IF and arithmetic are used.
"""
import random
import sys

from openpyxl import Workbook
from openpyxl.styles import Font

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
FIRST = 5
CITIES = ["Ashford", "Bristol", "Carlow", "Dunmore", "Elmswick", "Fairhaven", "Glenrock", "Hartwell", "Ironbridge", "Jarrow",
          "Kingsmoor", "Larchmont", "Marlow", "Northam", "Oakhurst", "Pemberton", "Quarry Bay", "Redcliffe", "Stanmore", "Thornbury",
          "Upton", "Verwood", "Whitby", "Yarmouth", "Zennor"]
REGIONS = ["North", "South", "East", "West", "Central"]
SURCHARGE = [0.092, 0.088, 0.095, 0.101, 0.098, 0.105, 0.112, 0.108, 0.240, 0.103, 0.097, 0.090]


def build(path, shipments=7400, lanes=600, seed=20261217):
    rng = random.Random(seed)
    wb = Workbook()
    bold = Font(bold=True)

    # ---- Rates
    ra = wb.active
    ra.title = "Rates"
    ra["A1"] = "Meridian Freight - FY2027 rate inputs"
    ra["A1"].font = bold
    ra["A4"], ra["B4"], ra["C4"] = "Month", "Name", "Fuel surcharge (% of linehaul)"
    for i, m in enumerate(MONTHS):
        r = FIRST + i
        ra["A%d" % r], ra["B%d" % r], ra["C%d" % r] = i + 1, m, SURCHARGE[i]
        ra["C%d" % r].number_format = "0.0%"
    ra["E4"], ra["G4"] = "Parameter", "Value"
    for r, label, v in ((5, "Service class A multiplier", 1.25), (6, "Service class B multiplier", 1.0), (7, "Service class C multiplier", 0.85),
                        (10, "Detention ($ per hour)", 85), (11, "Handling ($ per pallet)", 14)):
        ra["E%d" % r], ra["G%d" % r] = label, v
    ra.column_dimensions["C"].width = 30
    ra.column_dimensions["E"].width = 28

    # ---- Lanes
    la = wb.create_sheet("Lanes")
    la["A1"] = "Lane rate card"
    la["A1"].font = bold
    for i, h in enumerate(["Lane", "Origin", "Destination", "Distance (km)", "Base rate ($/tonne-km)", "Region"]):
        la.cell(row=4, column=i + 1, value=h).font = bold
    ids = []
    for k in range(lanes):
        r = FIRST + k
        o, d = rng.sample(CITIES, 2)
        ids.append("L%04d" % (k + 1))
        la["A%d" % r], la["B%d" % r], la["C%d" % r] = ids[-1], o, d
        la["D%d" % r] = rng.randrange(120, 2400, 5)
        la["E%d" % r] = round(rng.uniform(0.045, 0.110), 4)
        la["F%d" % r] = rng.choice(REGIONS)
    lane_last = FIRST + lanes - 1

    # ---- Shipments (data, month ordered)
    sh = wb.create_sheet("Shipments")
    sh["A1"] = "Shipment ledger FY2027"
    sh["A1"].font = bold
    heads = ["Shipment", "Month", "Lane", "Tonnes", "Class", "Declared value ($)", "Detention (h)", "Pallets", "Customer",
             "Lane row", "Linehaul ($)", "Total cost ($)"]
    for i, h in enumerate(heads):
        sh.cell(row=4, column=i + 1, value=h).font = bold
    last = FIRST + shipments - 1
    weights = [1.0, 0.95, 1.05, 1.0, 1.02, 1.0, 0.98, 1.0, 1.1, 1.08, 1.12, 1.2]
    per_month = [round(shipments * w / sum(weights)) for w in weights]
    per_month[-1] += shipments - sum(per_month)
    r = FIRST
    n = 0
    for m, cnt in enumerate(per_month, start=1):
        for _ in range(cnt):
            n += 1
            sh["A%d" % r] = "S%06d" % n
            sh["B%d" % r] = m
            sh["C%d" % r] = rng.choice(ids)
            sh["D%d" % r] = round(rng.uniform(1, 28), 1)
            sh["E%d" % r] = rng.choices(["A", "B", "C"], weights=[2, 5, 3])[0]
            sh["F%d" % r] = rng.randrange(2000, 180000, 50)
            sh["G%d" % r] = rng.choices([0, 0, 0, 1, 2, 4, 6], weights=[8, 8, 8, 3, 2, 1, 1])[0] + (1 if m >= 11 and rng.random() < 0.3 else 0)
            sh["H%d" % r] = rng.randrange(1, 27)
            sh["I%d" % r] = "C%03d" % rng.randrange(1, 121)
            sh["J%d" % r] = "=MATCH(C%d,Lanes!$A$%d:$A$%d,0)" % (r, FIRST, lane_last)
            sh["K%d" % r] = ("=D%d*INDEX(Lanes!$D$%d:$D$%d,J%d)*INDEX(Lanes!$E$%d:$E$%d,J%d)*IF(E%d=\"A\",Rates!$G$5,IF(E%d=\"B\",Rates!$G$6,Rates!$G$7))"
                             % (r, FIRST, lane_last, r, FIRST, lane_last, r, r, r))
            sh["L%d" % r] = "=K%d*(1+INDEX(Rates!$C$5:$C$16,B%d))+G%d*Rates!$G$10+H%d*Rates!$G$11" % (r, r, r, r)
            r += 1
    for c in "KL":
        for rr in range(FIRST, last + 1):
            sh["%s%d" % (c, rr)].number_format = "#,##0.00"

    # ---- Summary
    su = wb.create_sheet("Summary", 0)
    su["A1"] = "Meridian Freight - FY2027 freight cost summary ($)"
    su["A1"].font = bold
    for i, h in enumerate(["Month", "Shipments", "Tonnes", "Freight cost ($)", "Cost per tonne ($)", "Fuel surcharge"]):
        su.cell(row=4, column=i + 1, value=h).font = bold
    rng_b, rng_d, rng_l = ("Shipments!$B$%d:$B$%d" % (FIRST, last), "Shipments!$D$%d:$D$%d" % (FIRST, last), "Shipments!$L$%d:$L$%d" % (FIRST, last))
    for i, m in enumerate(MONTHS):
        rr = FIRST + i
        su["A%d" % rr] = i + 1
        su["B%d" % rr] = "=COUNTIF(%s,A%d)" % (rng_b, rr)
        su["C%d" % rr] = "=SUMIFS(%s,%s,A%d)" % (rng_d, rng_b, rr)
        su["D%d" % rr] = "=SUMIFS(%s,%s,A%d)" % (rng_l, rng_b, rr)
        su["E%d" % rr] = "=D%d/C%d" % (rr, rr)
        su["F%d" % rr] = "=Rates!C%d" % (FIRST + i)
        su["D%d" % rr].number_format = "#,##0"
        su["E%d" % rr].number_format = "#,##0.00"
        su["F%d" % rr].number_format = "0.0%"
    su["A17"] = "FY2027"
    su["B17"], su["C17"], su["D17"] = "=SUM(B5:B16)", "=SUM(C5:C16)", "=SUM(D5:D16)"
    su["E17"] = "=D17/C17"
    su["D17"].number_format = "#,##0"
    su["E17"].number_format = "#,##0.00"
    su.column_dimensions["A"].width = 12

    # ---- LaneSummary
    ls = wb.create_sheet("LaneSummary")
    ls["A1"] = "Annual totals by lane"
    ls["A1"].font = bold
    for i, h in enumerate(["Lane", "Tonnes", "Freight cost ($)"]):
        ls.cell(row=4, column=i + 1, value=h).font = bold
    rng_c = "Shipments!$C$%d:$C$%d" % (FIRST, last)
    for k in range(lanes):
        rr = FIRST + k
        ls["A%d" % rr] = ids[k]
        ls["B%d" % rr] = "=SUMIFS(%s,%s,A%d)" % (rng_d, rng_c, rr)
        ls["C%d" % rr] = "=SUMIFS(%s,%s,A%d)" % (rng_l, rng_c, rr)
        ls["C%d" % rr].number_format = "#,##0"
    wb.save(path)


if __name__ == "__main__":
    build(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 7400)
