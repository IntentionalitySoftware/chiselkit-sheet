"""Generated DAGs and edit prefixes for the M5-EVAL-1 safety boundary."""

import random

from corpus import batch, cell


def books(seed):
    rng = random.Random(seed)
    cases = []

    def add(name, *transactions):
        batches = [batch(t) for t in transactions]
        for i in range(1, len(batches) + 1):
            cases.append(dict(name=f"{name}/{i}", request=dict(batches=batches[:i])))

    add("controls", [cell(1, 1, "=0.1+0.2"),
                     cell(2, 1, "=XIRR({-1000,300,400,500},{45000,45200,45400,45700})"),
                     cell(3, 1, "=#CIRC!"), cell(4, 1, "=IFERROR(A3,17)"),
                     cell(5, 1, '=IF(A4>0,"αβ","")'), cell(6, 1, "=A5=\"αβ\"")])

    loan = [cell(1, 1, "25000"), cell(1, 2, "0.06875"), cell(1, 3, "36"),
            cell(1, 4, "=-PMT(B1/12,C1,A1)"), cell(2, 1, "=A1"),
            cell(1, 5, "=SUM(B2:B37)"), cell(1, 6, "=IF(ABS(A38)<0.00001,TRUE,FALSE)")]
    for r in range(2, 38):
        loan.extend([cell(r, 2, f"=A{r}*$B$1/12"), cell(r, 3, f"=$D$1-B{r}"),
                     cell(r + 1, 1, f"=A{r}-C{r}")])
    add("amortization", loan, [cell(1, 2, "0.0275")], [cell(1, 1, "4700")])

    # Low IDs follow high IDs in tab order. The lowest address depends on
    # later rows and a later sheet, including a spilled child (not an anchor).
    for reverse in (False, True):
        tabs = [(91, "Inputs"), (7, "Prices")]
        ops = [dict(op="add_sheet", sheet_id=s, name=n) for s, n in
               (reversed(tabs) if reverse else tabs)]
        writes = [
            cell(1, 1, "=Prices!D2+SUM(Inputs!A1:A6)"),
            cell(2, 1, "=IFERROR(Prices!C1,Inputs!A3)"),
            cell(3, 1, "=IF(A2<0,A1,Prices!D1)"),
            cell(4, 1, "=INDEX(Inputs!A1:A6,Prices!B1)"),
            cell(1, 2, "4", 7), cell(1, 3, "=1/Inputs!B1", 7),
            cell(1, 4, "=SORT(UNIQUE(Inputs!A1:A6))", 7),
            cell(1, 2, "0", 91),
            *[cell(i, 1, n, 91) for i, n in enumerate(("12", "-3", "12", "5", "7", "-3"), 1)],
        ]
        rng.shuffle(writes)
        add(f"spill-tabs-{reverse}", ops + writes,
            [cell(1, 2, "2", 91), cell(5, 1, "-3", 91), cell(1, 2, "1", 7)],
            [cell(i, 1, "5", 91) for i in range(1, 7)],
            [cell(6, 1, "-2.125", 91), cell(3, 1, "=IF(A2<0,A1,A4)")])

    for i in range(6):
        # Every edge goes strictly to a larger row. A forward chain goes
        # through the evaluator restart budget; its second edge creates fan-in.
        n = 140
        writes = [cell(n, 1, "3.125"), cell(n + 1, 1, "0.375")]
        for r in range(n - 1, 0, -1):
            a, b = f"A{r + 1}", f"A{rng.randrange(r + 1, n + 2)}"
            expr = rng.choice([f"{a}+{b}*0.03125", f"AVERAGE({a},{b})",
                               f"IF({b}>=0,{a}*0.9,{b})", f"{a}/(1+ABS({b}))"])
            writes.append(cell(r, 1, "=" + expr))
        rng.shuffle(writes)
        add(f"dag-{i}", writes, [cell(n, 1, str(rng.uniform(-4, 4)))],
            [cell(n // 2, 1, f"=A{n}+A{n+1}"), cell(n + 1, 1, "0.625")])
    return cases
