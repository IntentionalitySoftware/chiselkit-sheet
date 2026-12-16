"""Generate the session C fixture: a 5,000-row transactions CSV and the target workbook with its summary layout."""
import csv
import random
import sys
from datetime import date, timedelta

from openpyxl import Workbook
from openpyxl.styles import Font

CATEGORIES = ["Payroll", "Rent", "Software", "Travel", "Meals", "Marketing", "Professional Fees", "Insurance", "Utilities",
              "Office Supplies", "Equipment", "Taxes & Licenses"]
WEIGHT = {"Payroll": 3, "Rent": 1, "Software": 3, "Travel": 5, "Meals": 6, "Marketing": 4, "Professional Fees": 2,
          "Insurance": 1, "Utilities": 2, "Office Supplies": 5, "Equipment": 2, "Taxes & Licenses": 1}
SCALE = {"Payroll": (4000, 18000), "Rent": (6000, 9000), "Software": (40, 2500), "Travel": (60, 2400), "Meals": (12, 260),
         "Marketing": (200, 9000), "Professional Fees": (500, 12000), "Insurance": (800, 3500), "Utilities": (90, 1200),
         "Office Supplies": (8, 420), "Equipment": (150, 7000), "Taxes & Licenses": (100, 4000)}
VENDORS = ["Acme Corp", "Blue Harbor LLC", "Cobalt Systems", "Delta Air", "Evergreen Foods", "Fulton & Sons", "Granite Partners",
           "Helix Cloud", "Ironwood Supply", "Juniper Print", "Keystone Utilities", "Lumen Media", "Meridian Hotels", "Northgate Legal",
           "Orbit Software", "Pioneer Rentals", "Quill Stationers", "Redwood Insurance", "Summit Staffing", "Tidewater Energy"]
MEMOS = ["", "", "monthly", "invoice 2025", "Q-end true-up", "client visit, site A", "annual renewal", "expedited, rush", "per contract", "adjustment"]
MONTHS = ["2025-%02d" % m for m in range(1, 13)]


def build_csv(path, rows=5000, seed=20261216):
    rng = random.Random(seed)
    cats = [c for c in CATEGORIES for _ in range(WEIGHT[c])]
    start = date(2025, 1, 1)
    out = []
    for i in range(rows):
        d = start + timedelta(days=rng.randrange(365))
        cat = rng.choice(cats)
        lo, hi = SCALE[cat]
        amt = round(rng.uniform(lo, hi), 2)
        if rng.random() < 0.03:
            amt = -amt
        out.append(["T%06d" % (i + 1), d.isoformat(), d.strftime("%Y-%m"), "6%03d" % (CATEGORIES.index(cat) * 10 + 100), cat,
                    rng.choice(VENDORS), "%.2f" % amt, rng.choice(MEMOS)])
    out.sort(key=lambda r: (r[1], r[0]))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["txn_id", "date", "month", "account", "category", "vendor", "amount", "memo"])
        w.writerows(out)


def build_template(path):
    wb = Workbook()
    bold = Font(bold=True)
    wb.active.title = "Transactions"
    s = wb.create_sheet("Summary")
    s["A1"] = "Spend by category and month ($)"
    s["A1"].font = bold
    s["A3"] = "Category"
    for i, m in enumerate(MONTHS):
        s.cell(row=3, column=2 + i, value=m).font = bold
    s["N3"] = "Total"
    s["N3"].font = bold
    for k, cat in enumerate(CATEGORIES):
        r = 4 + k
        s["A%d" % r] = cat
        s["N%d" % r] = "=SUM(B%d:M%d)" % (r, r)
    s["A16"] = "Total"
    s["A16"].font = bold
    for i in range(13):
        col = chr(ord("B") + i)
        s["%s16" % col] = "=SUM(%s4:%s15)" % (col, col)
    s["A18"] = "Check: summary total minus sum of Transactions amounts (should be 0)"
    s["B18"] = "=N16-SUM(Transactions!G2:G5001)"
    s.column_dimensions["A"].width = 30
    for r in range(4, 17):
        for i in range(13):
            s.cell(row=r, column=2 + i).number_format = "#,##0.00"
    wb.save(path)


if __name__ == "__main__":
    build_csv(sys.argv[1])
    build_template(sys.argv[2])
