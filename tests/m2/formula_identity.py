"""Read the pinned oracle's stored formula bits independently of displayed values."""

from redteam.transactions import batch, num, put


def scenarios():
    inputs = [
        "", "=", "'=", " =1", "＝1", "{=1}", "1", "TRUE", "#DIV/0!",
        "+A1", "-A1", "+1", "-1",
        "= ", "=\t", "=\n", "=\x00", "==", "=(", "=SUM(", "=NO_SUCH_NAME",
        "=1/0", "=#N/A", "=TRUE", "=1", '=""', '="="',
        '="é"', '="e\u0301"', '="a\n\tb"', '=1=1',
        "=A1", "=$A$1", "=+A1", "=-A1", "= A1 ", "=sum(A1)", "=SUM(A1)",
        "=_xlfn.ISFORMULA(A1)", "=IF(FALSE,1/0,A1)", "={1}",
    ]
    driver, anchor, child = [(1, r, 1) for r in (1, 3, 4)]
    rows = range(6, 6 + len(inputs))
    probes = {(1, r, 1): (1, r, 2) for r in [1, 3, 4, *rows]}
    watches = [put(p, f"=ISFORMULA(A{r})") for (_, r, _), p in probes.items()]
    matrix = [put((1, r, 1), raw) for r, raw in zip(rows, inputs, strict=True)]
    true, false = ["boolean", True], ["boolean", False]
    return [dict(name="stored-formula-identity", cells=[*probes, *probes.values()],
                 formula_probes=probes, batches=[
        batch([put(driver, "2"), put(anchor, "=SEQUENCE(2,1,A1)"), *matrix, *watches],
              (probes[anchor], true), (child, num(3)), (probes[child], false)),
        batch([put(driver, "7")], (anchor, num(7)), (child, num(8))),
        batch([put(child, "=8")], (anchor, ["error", "#SPILL!"]), (probes[child], true)),
        batch([put(child, "=")], (child, ["text", "="]), (probes[child], false)),
        batch([put(child, "")], (child, num(8)), (probes[child], false)),
        batch([put(anchor, "'=SEQUENCE(2,1,A1)"), put(anchor, "=a1")],
              (anchor, num(7)), (probes[anchor], true), (probes[child], false)),
        batch([put(anchor, '=A1'), put(anchor, "+A1")], (anchor, num(7)), (probes[anchor], true)),
        batch([put(anchor, "-A1")], (anchor, num(-7)), (probes[anchor], true)),
        batch([put(anchor, "= "), put(anchor, "")], (probes[anchor], false)),
    ])]
