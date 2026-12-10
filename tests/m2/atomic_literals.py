"""Atomic spill overrides, ordered sheet appends and literal formula metadata."""

from redteam.transactions import add, batch, num, put


def scenarios():
    a, child, dependent = (1, 1, 1), (1, 2, 1), (1, 1, 4)
    high = 2**32 - 1
    peer = (high, 1, 1)
    name = "Q'4"
    new = add(high, name)
    pre = [(a, num(8)), (child, num(9)), (dependent, num(10))]
    yield dict(name="atomic-override-append-retry", cells=[a, child, dependent, peer],
               batches=[
                   batch([put(a, "=SEQUENCE(2,1,8)"), put(dependent, "=A2+1")], *pre),
                   batch([put(child, "'#SPILL!"), new, put(peer, "=Sheet1!A2"),
                          put(child, ""), add(7, name.lower())], *pre, reject=True),
                   batch([put(child, "'#SPILL!"), new, put(peer, "=Sheet1!A2")],
                         (a, ["error", "#SPILL!"]), (child, ["text", "#SPILL!"]),
                         (peer, ["text", "#SPILL!"])),
                   batch([put(child, "=1/0"), add(7, "New"), put(child, ""),
                          put(dependent, "='Q''4'!A1+1")], *pre, (peer, num(9))),
                   batch([put(a, "{=1}"), put(child, "'"), put(peer, "=ISFORMULA(Sheet1!A1)")],
                         (a, ["text", "{=1}"]), (child, ["text", ""]),
                         (peer, ["boolean", False])),
               ])

    probe = (1, 1, 2)
    yield dict(name="atomic-equals-is-literal", cells=[a, probe], batches=[
        batch([put(a, "="), put(probe, "=ISFORMULA(A1)")],
              (a, ["text", "="]), (probe, ["boolean", False])),
        batch([put(a, '="="')], (a, ["text", "="]), (probe, ["boolean", True])),
        batch([put(a, "=")], (a, ["text", "="]), (probe, ["boolean", False])),
    ])

    payload = "λ\u0000e\u0301" * 1100
    corner = (high, 1_048_576, 16_384)
    literal = "'" + payload
    formula = '="' + payload + '"'
    seed = 2**63 - 1
    yield dict(name="resume-spill-and-equal-display-formula", reopen_after=2, seeded=True,
               cells=[a, child, probe, corner], batches=[
                   batch([new, put(corner, formula), put(a, "=SEQUENCE(2)"),
                          put(probe, "=RAND()")], (corner, ["text", payload]),
                         (child, num(2)), seed=seed),
                   batch([put(child, "="), put(corner, literal)],
                         (child, ["text", "="]), (a, ["error", "#SPILL!"]),
                         (corner, ["text", payload]), clock_ms=-1, seed=1),
                   batch([put(corner, ""), put(child, ""), add(23, "Data"),
                          put(probe, "=NOW()"), add(17, "DATA")],
                         (corner, ["text", payload]), (a, ["error", "#SPILL!"]),
                         clock_ms=1000, reject=True),
                   batch([add(23, "Data"), put(child, ""), put(corner, formula)],
                         (corner, ["text", payload]), (child, num(2)), seed=seed),
                   batch([put(a, "="), put(corner, literal), put(corner, formula)],
                         (a, ["text", "="]), (child, ["blank"]),
                         (corner, ["text", payload]), clock_ms=-(2**63)),
               ])
