#!/usr/bin/env python3
"""Generate the demo DCF workbook as an M2 Edit list (book.json)."""
import json, sys
from pathlib import Path

A, M, V, L = 2, 3, 4, 5
LINES = int(sys.argv[2]) if len(sys.argv) > 2 else 0
ops = [
    {"op": "add_sheet", "sheet_id": A, "name": "Assumptions"},
    {"op": "add_sheet", "sheet_id": M, "name": "Model"},
    {"op": "add_sheet", "sheet_id": V, "name": "Valuation"},
]
def s(sheet, ref, value):
    col = ord(ref[0]) - 64
    row = int(ref[1:])
    ops.append({"op": "set", "sheet_id": sheet, "row": row, "col": col, "input": str(value)})

COLS = "CDEFG"
s(1, "A1", "Acme Corp - 5-year unlevered DCF (USD millions)")
s(1, "A2", "Edit through the facade only: Assumptions drive Model drive Valuation")

# Assumptions
s(A, "B2", "Company"); s(A, "C2", "Acme Corp")
s(A, "B4", "Fiscal year")
for i, c in enumerate(COLS): s(A, f"{c}4", 2027 + i)
s(A, "B5", "Revenue growth")
for c, g in zip(COLS, [0.12, 0.10, 0.08, 0.06, 0.05]): s(A, f"{c}5", g)
s(A, "B6", "EBIT margin")
for c, m in zip(COLS, [0.18, 0.19, 0.20, 0.21, 0.21]): s(A, f"{c}6", m)
for r, label, v in [(7, "Tax rate", 0.25), (8, "D&A % revenue", 0.04), (9, "Capex % revenue", 0.05),
                    (10, "NWC % incremental revenue", 0.10), (12, "WACC", 0.09), (13, "Terminal growth", 0.025),
                    (15, "Base revenue FY2026", 1000), (16, "Net debt", 250), (17, "Diluted shares (m)", 100)]:
    s(A, f"B{r}", label); s(A, f"C{r}", v)

# Model
labels = {4: "Fiscal year", 5: "Revenue", 6: "EBIT", 7: "Taxes", 8: "NOPAT", 9: "D&A", 10: "Capex",
          11: "Change in NWC", 12: "Unlevered FCF", 13: "Period", 14: "Discount factor", 15: "PV of FCF"}
for r, l in labels.items(): s(M, f"B{r}", l)
for i, c in enumerate(COLS):
    prev_rev = "Assumptions!$C$15" if i == 0 else f"{COLS[i-1]}5"
    s(M, f"{c}4", f"=Assumptions!{c}4")
    if LINES:
        s(M, f"{c}5", f"=SUM(Lines!{c}2:{c}{LINES + 1})")
    else:
        s(M, f"{c}5", f"={prev_rev}*(1+Assumptions!{c}5)")
    s(M, f"{c}6", f"={c}5*Assumptions!{c}6")
    s(M, f"{c}7", f"=-{c}6*Assumptions!$C$7")
    s(M, f"{c}8", f"={c}6+{c}7")
    s(M, f"{c}9", f"={c}5*Assumptions!$C$8")
    s(M, f"{c}10", f"=-{c}5*Assumptions!$C$9")
    s(M, f"{c}11", f"=-({c}5-{prev_rev})*Assumptions!$C$10")
    s(M, f"{c}12", f"=SUM({c}8:{c}11)")
    s(M, f"{c}13", f"={c}4-Assumptions!$C$4+1")
    s(M, f"{c}14", f"=1/(1+Assumptions!$C$12)^{c}13")
    s(M, f"{c}15", f"={c}12*{c}14")

# Optional revenue build-up by product line (scale variant): base revenue split
# evenly over LINES lines, each grown by the same assumption path.
if LINES:
    ops.append({"op": "add_sheet", "sheet_id": L, "name": "Lines"})
    s(L, "A1", "Product line"); s(L, "B1", "FY2026")
    for i, c in enumerate(COLS): s(L, f"{c}1", 2027 + i)
    for k in range(LINES):
        r = k + 2
        s(L, f"A{r}", f"Line {k + 1}")
        s(L, f"B{r}", f"=Assumptions!$C$15/{LINES}")
        for i, c in enumerate(COLS):
            prev = "B" if i == 0 else COLS[i - 1]
            s(L, f"{c}{r}", f"={prev}{r}*(1+Assumptions!{c}$5)")

# Valuation
vrows = [
    (4, "Sum of PV of FCF", "=SUM(Model!C15:G15)"),
    (5, "Terminal value (Gordon)", "=Model!G12*(1+Assumptions!C13)/(Assumptions!C12-Assumptions!C13)"),
    (6, "PV of terminal value", "=C5*Model!G14"),
    (7, "Enterprise value", "=C4+C6"),
    (8, "Net debt", "=Assumptions!C16"),
    (9, "Equity value", "=C7-C8"),
    (10, "Value per share (USD)", "=C9/Assumptions!C17"),
    (11, "Terminal value % of EV", "=C6/C7"),
    (12, "Implied exit EV/EBIT", "=C5/Model!G6"),
]
for r, l, f in vrows:
    s(V, f"B{r}", l); s(V, f"C{r}", f)

# Sensitivity: value per share across WACC (rows) x terminal growth (cols)
s(V, "B14", "Sensitivity: value per share, WACC (down) x terminal growth (across)")
for j, c in enumerate(COLS):
    s(V, f"{c}15", f"=Assumptions!$C$13+{(j - 2) * 0.005}")
for i in range(5):
    r = 16 + i
    s(V, f"B{r}", f"=Assumptions!$C$12+{(i - 2) * 0.01}")
    for c in COLS:
        w, g = f"$B{r}", f"{c}$15"
        pv = "+".join(f"Model!{mc}12/(1+{w})^Model!{mc}13" for mc in COLS)
        tv = f"Model!$G$12*(1+{g})/({w}-{g})/(1+{w})^Model!$G$13"
        s(V, f"{c}{r}", f"=({pv}+{tv}-Assumptions!$C$16)/Assumptions!$C$17")

out = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("book.json"))
out.write_text(json.dumps(ops, indent=0) + "\n")
print(f"{len(ops)} ops, {sum(1 for o in ops if o.get('input','').startswith('='))} formulas -> {out}")
