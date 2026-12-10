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
