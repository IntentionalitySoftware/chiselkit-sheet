"""Canonical typed transitions and replay at SQLite record-width boundaries."""

from redteam.transactions import add, batch, put


def typed_wire():
    source, echo = (1, 1, 1), (1, 1, 2)
    zero = ["number", "0000000000000000"]
    unusual = "".join(map(chr, range(32))) + '"\\/\x7f\x85\u2028\u2029\ufeff𝄞éé'
    steps = [
        ("-0", ["number", "8000000000000000"]),
        ("0", zero),
        ("5e-324", ["number", "0000000000000001"]),
        ("-5e-324", ["number", "8000000000000001"]),
        ("2.2250738585072014e-308", ["number", "0010000000000000"]),
        ("1.7976931348623157e308", ["number", "7fefffffffffffff"]),
        ("1", ["number", "3ff0000000000000"]),
        ("1.0000000000000002", ["number", "3ff0000000000001"]),
        ("9007199254740993", ["number", "4340000000000000"]),
        ("9007199254740992", ["number", "4340000000000000"]),
        ("TRUE", ["boolean", True]),
        ("'TRUE", ["text", "TRUE"]),
        ("#DIV/0!", ["error", "#DIV/0!"]),
        ("'#DIV/0!", ["text", "#DIV/0!"]),
        ("'", ["text", ""]),
        ("", ["blank"]),
        ('=IF(TRUE,"é","é")', ["text", "é"]),
        ('=IF(TRUE,"é","é")', ["text", "é"]),
        ("'" + unusual, ["text", unusual]),
    ]
    batches = []
    for i, (raw, value) in enumerate(steps):
        writes = [put(source, raw)]
        if not i:
            writes.insert(0, put(echo, "=A1"))
        batches.append(batch(writes, (source, value), (echo, zero if not raw else value)))
    batches.append(batch([put(echo, ""), put(source, "42"), put((0, 1, 1), "1")],
                         (source, steps[-1][1]), (echo, steps[-1][1]), reject=True))
    batches.append(batch([], (source, steps[-1][1]), (echo, steps[-1][1])))
    return dict(name="wire-typed-transitions", cells=[source, echo], batches=batches)


def record_widths():
    high = 2**32 - 1
    cell = (high, 1048576, 16384)
    new = add(high, "𐀀\x00éé")
    retry = [new, put(cell, "old"), put(cell, ""), put(cell, "'=not a formula")]
    batches = [
        batch(retry + [add(2, "Sheet1")], reject=True),
        batch([], clock_ms=-(2**63), seed=2**63 - 1),
        batch(retry, (cell, ["text", "=not a formula"]), clock_ms=2**63 - 1),
    ]
    batches.extend(batch([]) for _ in range(124))
    value = "漢\x00\n" * 2048
    final = ["number", "405fc00000000000"]
    batches += [
        batch([put(cell, "'" + value), put(cell, ""), put((high, 0, 1), "9")],
              (cell, ["text", "=not a formula"]), reject=True),
        batch([put(cell, str(i)) for i in range(130)] + [put(cell, "'" + value)],
              (cell, ["text", value]), clock_ms=-129, seed=128),
        batch([put(cell, ""), put(cell, "127")], (cell, final)),
        batch([], (cell, final)),
        batch([put(cell, "")], (cell, final), seed=2**64 - 1, reject=True),
    ]
    return dict(name="wire-journal-record-widths", cells=[cell], batches=batches)


def scenarios():
    return [typed_wire(), record_widths()]
