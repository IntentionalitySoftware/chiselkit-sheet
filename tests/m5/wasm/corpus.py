"""Acyclic same-target parity cases. Cycles and keyed draws have separate referees."""

import random


def cell(row, col, value, sheet_id=1):
    return dict(op="set", sheet_id=sheet_id, row=row, col=col, input=value)


def batch(ops, clock=1711846800000, seed=41):
    return dict(ops=ops, clock_ms=clock, seed=seed)


def corpus(seed):
    cases = []

    def add(name, tier, *batches):
        for i in range(len(batches)):
            cases.append((f"{name}:{i + 1}", tier, {"batches": batches[:i + 1]}))

    def column(name, tier, values, *extra):
        add(name, tier, batch([cell(i, 1, s) for i, s in enumerate(values, 1)]), *extra)

    column("arith", 0, ["4.125", "-2", "=A1+A2", "=AVERAGE(A1:A3)",
                         "=IF(A3>0,ROUND(A4,3),0)", "=1/0", "=0.1+0.2",
                         "=SUM(A1:A3)", "=MIN(A1:A3)+MAX(A1:A3)", "=\"\"",
                         "'=literal", "=A6", "=IF(TRUE,TRUE,FALSE)"],
           batch([cell(1, 1, "7")]))
    add("sheets", 0, batch([dict(op="add_sheet", sheet_id=19, name="Other"),
                            cell(4, 5, "33", 19), cell(1, 1, "=Other!E4*2")]),
        batch([cell(4, 5, "-0.125", 19)]))
    column("table", 1, ["7", "9", "11", "=INDEX(A1:A3,MATCH(9,A1:A3,0))",
                        '=XLOOKUP(12,A1:A3,A1:A3,"absent")',
                        '=SUMIFS(A1:A3,A1:A3,">7")', '=COUNTIFS(A1:A3,">7")',
                        '=YEAR(DATE(2024,2,29))', '=LEFT("αβγ",2)'])
    add("spill", 1, batch([cell(i, 1, str(n)) for i, n in enumerate([8, 2, 8, 5], 1)]
                          + [cell(1, 2, "=UNIQUE(A1:A4)"), cell(1, 3, "=SORT(A1:A4)"),
                             cell(1, 4, "=FILTER(A1:A4,A1:A4>3)")]),
        batch([cell(1, 1, "2")]))
    column("finance", 2, ["=NPV(0.1,-1000,300,400,500)", "=PMT(0.05/12,360,250000)",
                          "=IRR({-100,30,40,50,10})", "=PV(0.06,10,-1000)",
                          "=FV(0.04,5,-100,-1000)",
                          "=XIRR({-1000,300,400,500},{45000,45200,45400,45700})",
                          "=RATE(60,-200,10000)", "=LET(x,5,y,x*2,x+y)",
                          "=LAMBDA(a,a*a)(7)", "=DB(100000,1000,5,2)", "=MIRR({-100,20,90},0.1,0.05)"])
    column("wasm", 3, ['=INFO("system")', '=REGEXTEST("abc123","[0-9]+")',
                       '=EXP(1)*PI()', '=NORM.DIST(1.2,0,1,TRUE)',
                       '=GAMMALN(4.5)', '=T.INV(0.95,10)', '=SQRT(-1)'])
    column("clock", 3, ['=NOW()', '=TODAY()', '=NOW("Asia/Kolkata")',
                        '=NOW("Australia/Lord_Howe")', '=NOW("Europe/London")',
                        '=NOW("America/New_York")', '=NOW("bad/zone")'],
           batch([cell(8, 1, "update")], 1730000000000))
    column("zone-case", 3, ['=NOW("America/Chicago")', '=NOW("america/chicago")',
                            '=NOW("aMeRiCa/cHiCaGo")'])
    add("vancouver-winter-midnight", 3,
        batch([cell(1, 1, '=TODAY("America/Vancouver")')], clock=1796110200000))
    add("new-york-midnight-after-2100-spring-forward", 3,
        batch([cell(1, 1, '=TODAY("America/New_York")')], clock=4108768200000))
    rng = random.Random(seed)
    for i in range(12):
        ops = [cell(1, 1, str(rng.uniform(-75, 75)))]
        for row in range(2, 30):
            a, b = (rng.randrange(1, row) for _ in range(2))
            expression = rng.choice([f"A{a}/(1+A{b}*A{b})", f"A{a}+A{b}*0.3",
                                     f"IF(A{a}<A{b},A{a},A{b})", f"AVERAGE(A{a},A{b})"])
            ops.append(cell(row, 1, "=" + expression))
        add(f"dag{i}", 0, batch(ops), batch([cell(1, 1, str(rng.uniform(-1, 1)))]))
    return cases
