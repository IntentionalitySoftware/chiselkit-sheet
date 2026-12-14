"""Bench workbooks: small (50 cells via one apply), table10k.csv (values only),
dcf-flat.csv (the locked dcf fixture's 1,000 projects on one sheet, drivers inlined,
13,000 formulas, arithmetic + SUM only) and dcf.xlsx (the locked 4-sheet fixture)."""
import csv, io, json, random, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
rng = random.Random(20261214)

def col(n):
    s = ""
    while n: n, r = divmod(n - 1, 26); s = chr(65 + r) + s
    return s

# small: a 50-cell budget, 10 rows x 5 columns (text, 2 inputs, 2 formulas)
small = [{"ref": "A1", "input": "Item"}, {"ref": "B1", "input": "Qty"}, {"ref": "C1", "input": "Price"},
         {"ref": "D1", "input": "Amount"}, {"ref": "E1", "input": "Share"}]
for r in range(2, 11):
    small += [{"ref": f"A{r}", "input": f"Item {r-1}"}, {"ref": f"B{r}", "input": str(rng.randint(1, 50))},
              {"ref": f"C{r}", "input": f"{rng.uniform(1, 90):.2f}"}, {"ref": f"D{r}", "input": f"=ROUND(B{r}*C{r},2)"},
              {"ref": f"E{r}", "input": f"=IF(D$12=0,0,D{r}/D$12)"}]
small += [{"ref": "D12", "input": "=SUM(D2:D10)"}]
small = small[:50]
(OUT / "small.json").write_text(json.dumps(small))

# table10k.csv: an order export, 1,000 rows x 10 columns (+ header) = 10,010 cells
regions = ["North", "South", "East", "West", "Central"]
products = ["Widget", "Gadget", "Sprocket", "Gizmo", "Doohickey", "Thingamajig"]
channels = ["Web", "Retail", "Partner", "Phone"]
buf = io.StringIO(); w = csv.writer(buf, lineterminator="\r\n")
w.writerow(["Order", "Date", "Region", "Product", "Channel", "Units", "Unit price", "Discount", "Revenue", "Cost"])
for i in range(1, 1001):
    units = rng.randint(1, 400); price = round(rng.uniform(2, 250), 2); disc = round(rng.choice([0, 0, 0.05, 0.1, 0.15]), 2)
    rev = round(units * price * (1 - disc), 2)
    w.writerow([f"SO-{100000+i}", f"2026-{rng.randint(1,12):02d}-{rng.randint(1,28):02d}", rng.choice(regions),
                rng.choice(products), rng.choice(channels), units, price, disc, rev, round(rev * rng.uniform(0.4, 0.8), 2)])
(OUT / "table10k.csv").write_text(buf.getvalue())

# dcf-flat.csv
dcf = json.loads((ROOT / "tests/fixtures/dcf.json").read_text())
drivers = {c[1]: c for c in dcf["cells"] if c[0] == 2 and c[2] == 2}
names = {}
grid = {}
for k, (name, ref) in enumerate(dcf["names"][:5]):           # numeric drivers only
    m = re.match(r"Drivers!\$B\$(\d+)", ref); row = int(m[1])
    grid[(1, 20 + k)] = name; grid[(2, 20 + k)] = drivers[row][3]
    names[name] = f"${col(20 + k)}$2"
for s, r, c, t in dcf["cells"]:
    if s != 3 or r < 3: continue
    if t.startswith("="):
        for name, ref in names.items(): t = re.sub(rf"\b{name}\b", ref, t)
    grid[(r, c)] = t
grid[(1, 1)] = "Operating project DCF (flat)"
grid[(1005, 1)] = "Total"
for c in (2, 6, 7, 11, 17, 18): grid[(1005, c)] = f"=SUM({col(c)}4:{col(c)}1003)"
rows = max(r for r, _ in grid); cols = max(c for _, c in grid)
buf = io.StringIO(); w = csv.writer(buf, lineterminator="\r\n")
for r in range(1, rows + 1): w.writerow([grid.get((r, c), "") for c in range(1, cols + 1)])
(OUT / "dcf-flat.csv").write_text(buf.getvalue())
print("dcf-flat cells", len(grid), "formulas", sum(1 for v in grid.values() if v.startswith("=")))

# dcf.xlsx: the locked fixture as Excel would hold it (openpyxl, no cached values)
from openpyxl import Workbook
from openpyxl.workbook.defined_name import DefinedName
wb = Workbook(); wb.remove(wb.active)
ws = {sid: wb.create_sheet(name) for sid, name in dcf["sheets"]}
for sid, r, c, v in dcf["cells"]:
    if not v.startswith("="):
        try: v = float(v) if any(ch in v for ch in ".eE") else int(v)
        except ValueError: pass
    ws[sid].cell(row=r, column=c, value=v)
for name, ref in dcf["names"]: wb.defined_names[name] = DefinedName(name, attr_text=ref)
wb.save(OUT / "dcf.xlsx")
for p in sorted(OUT.iterdir()): print(p.name, p.stat().st_size)
