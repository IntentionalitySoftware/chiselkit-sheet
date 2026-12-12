"""The same workbook acceptance cases run against every real transport."""

import hashlib
import json
import statistics
import struct
import sys
import time
from io import BytesIO

import export_check as xlsx
from hosts import DEFAULTS
from reference import HERE, LOOKUPS, M5

sys.path.insert(0, str(M5 / "cycles"))
from rules import draw, num

FIXTURES = HERE / "fixtures"
BLANK = ["blank"]
LOAD = {"clock_ms": "1704067200000", "seed": "9007199254740993"}
FIRST = {"clock_ms": "1704153600000", "seed": "9007199254740992"}
SECOND = {"clock_ms": "1740787200000", "seed": "9223372036854775807"}
REVENUE = "=BaseRevenue*(1+GrowthRate)^3"
SIMPLE = {"sheets": [[1, "Sheet1"]], "names": []}


def fixture(name):
    return (FIXTURES / name).read_bytes()


def base_for(data, host=LOAD):
    kind = "xlsx" if data else "empty"
    prefix = f"m8:1:{kind}:{host['clock_ms']}:{host['seed']}:".encode()
    return dict(version=1, id=hashlib.sha256(prefix + data).hexdigest(), kind=kind, tx_id="0", **host)


def exact(actual, expected):
    assert json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True), (
        str(actual)[:600], str(expected)[:600])


def opened(result, base):
    handle = result["handle"]
    assert isinstance(handle, str) and handle
    exact(result, {"handle": handle, "base": base})
    return handle


def start(peer, data=b"", save=None):
    result = peer.call("open" if data else "create", file=data, save=save, **LOAD)
    return opened(result, base_for(data))


def restore(peer, data, deltas):
    base = base_for(data)
    return opened(peer.call("restore", file=data, base=base, deltas=deltas), base)


def close(peer, handle):
    assert peer.call("close", handle=handle) is None


def name(key, definition, *, scope=None, hidden=False):
    return {"name": key, "definition": definition, "scope": scope, "hidden": hidden}


def inspect(peer, handle, expected=SIMPLE):
    actual = peer.call("inspect", handle=handle)
    order = lambda entry: (entry["name"], entry["scope"] or 0)
    actual["names"].sort(key=order)
    exact(actual, {**expected, "names": sorted(expected["names"], key=order)})
    return actual


def area(sheet_id, top, left, bottom, right, canonical):
    return {"sheet_id": sheet_id, "top": top, "left": left, "bottom": bottom, "right": right, "canonical": canonical}


def read(peer, handle, ref, values, formulas=None, limit=5000):
    result = peer.call("read", handle=handle, ref=ref, limit=limit, formulas=formulas is not None)
    expected = {"rows": len(values), "cols": len(values[0]), "values": values}
    if formulas is not None:
        expected["formulas"] = formulas
    exact(result, expected)
    return result


def change(sheet_id, row, col, before, after, formula=None):
    digest = None
    if formula:
        h = 0xcbf29ce484222325
        for b in formula.encode():
            h = ((h ^ b) * 0x100000001b3) & ((1 << 64) - 1)
        digest = f"{h:016x}"
    return {"sheet_id": sheet_id, "row": row, "col": col, "before": before, "after": after, "formula_hash": digest}


def edits(*pairs):
    return [{"ref": r, "input": v} for r, v in pairs]


def outcome(data, tx, host, inputs, changes, dependents=()):
    delta = dict(version=1, base_id=base_for(data)["id"], tx_id=str(tx), edits=inputs, **host)
    diff = {"tx_id": str(tx), "changed_inputs": changes, "recomputed_dependents": list(dependents)}
    return {"diff": diff, "delta": delta}


def apply(peer, handle, expected, save=None):
    delta = expected["delta"]
    fields = {key: delta[key] for key in ("clock_ms", "seed", "edits")}
    actual = peer.call("apply", handle=handle, save=save, **fields)
    exact(actual, expected)
    return actual


def revenue(peer, answers):
    previous = None
    for i, filename in enumerate(xlsx.REVENUE):
        data = fixture(filename)
        row = 1 + 2 * i
        initial, final = answers[2*i:2*i+2]
        handle = start(peer, data)
        catalogue = {"sheets": [[1, "Assumptions"], [2, "Summary"]], "names": [
            name("GrowthRate", f"Assumptions!$B${row}"),
            name("BaseRevenue", f"Assumptions!$B${row+1}"),
            name("Year3Revenue", "Summary!$B$1")]}
        inspect(peer, handle, catalogue)
        for key, sid, r, tab in [("GrowthRate", 1, row, "Assumptions"),
                                 ("BaseRevenue", 1, row+1, "Assumptions"),
                                 ("Year3Revenue", 2, 1, "Summary")]:
            assert peer.call("resolve", handle=handle, ref=key) == area(
                sid, r, 2, r, 2, f"'{tab}'!$B${r}")
        read(peer, handle, "GrowthRate", [[num(.05)]], [[None]])
        read(peer, handle, "Year3Revenue", [[initial]], [[REVENUE]])
        if previous:
            read(peer, previous, "GrowthRate", [[num(.08)]])
            close(peer, previous)
        edit = outcome(data, 1, FIRST, edits(("GrowthRate", "8%")),
                       [change(1, row, 2, num(.05), num(.08))],
                       [change(2, 1, 2, initial, final, REVENUE)])
        committed = apply(peer, handle, edit)
        for cold in [False, True]:
            if cold:
                peer.restart()
                handle = restore(peer, data, [committed["delta"]])
            inspect(peer, handle, catalogue)
            read(peer, handle, f"B{row}", [[num(.08)]], [[None]])
            read(peer, handle, "Year3Revenue", [[final]], [[REVENUE]])
            if i:
                read(peer, handle, "B1", [[BLANK]], [[None]])
        cache, = struct.unpack(">d", bytes.fromhex(final[1]))
        xlsx.check(filename, BytesIO(peer.call("export", handle=handle)), cache)
        replacement = start(peer, fixture("replay.xlsx"))
        peer.call("resolve", handle=replacement, ref="GrowthRate", error="MissingName")
        close(peer, replacement)
        read(peer, handle, "Year3Revenue", [[final]], [[REVENUE]])
        previous = handle
    close(peer, previous)


def precedence(peer):
    data = fixture("precedence.xlsx")
    handle = start(peer, data)
    expressions, results = zip(*xlsx.PRECEDENCE.values())
    formulas = ["=" + f for f in expressions]
    values = [["text", text] for text in results]
    read(peer, handle, "A1", [[values[0]]], [[formulas[0]]])
    inputs = edits(*list(zip(xlsx.PRECEDENCE, formulas))[1:])
    apply(peer, handle, outcome(data, 1, FIRST, inputs,
          [change(1, 1, i+1, BLANK, values[i], formulas[i]) for i in range(1, len(formulas))]))
    read(peer, handle, "A1:D1", [values], [formulas])
    xlsx.check("precedence.xlsx", BytesIO(peer.call("export", handle=handle)))
    close(peer, handle)
    formula_text_roundtrip(peer)


def formula_text_roundtrip(peer):
    text = "SKU_x0041_"
    formulas = [[None, f'="{text}"', "=A1=B1"]]
    values = [[["text", text], ["text", text], ["boolean", True]]]
    book = start(peer)
    inputs = edits(("A1", text), ("B1", formulas[0][1]), ("C1", formulas[0][2]))
    peer.call("apply", handle=book, edits=inputs, **FIRST)
    read(peer, book, "A1:C1", values, formulas)
    exported = peer.call("export", handle=book)
    close(peer, book)
    reopened = start(peer, exported)
    read(peer, reopened, "A1:C1", values, formulas)
    close(peer, reopened)


def volatile(tx, host, a):
    seconds = int(host["clock_ms"]) // 1000
    random = draw(int(host["seed"]), tx, (1, 1, 2), 1)
    return [num(a), num(random), num(25569 + seconds//86400 + seconds%86400 / 86400), num(a+random)]


def replay_steps(data):
    formulas = [None, "=RAND()", "=NOW()", "=A1+B1"]
    stages = [volatile(i, host, i+1) for i, host in enumerate([LOAD, FIRST, SECOND, DEFAULTS])]
    assert stages[0][1] == stages[1][1] == ["number", "3fb693fd383e1e10"]
    assert stages[2][1] != stages[1][1]
    steps = []
    for tx, host in enumerate([FIRST, SECOND, DEFAULTS], 1):
        changes = [change(1, 1, i+1, stages[tx-1][i], stages[tx][i], formulas[i]) for i in range(4)]
        moved = [c for c in changes[1:] if c["before"] != c["after"]]
        steps.append(outcome(data, tx, host, edits(("A1", str(tx+1))), changes[:1], moved))
    return formulas, stages, steps


def replay(peer):
    data = fixture("replay.xlsx")
    base = base_for(data)
    formulas, stages, steps = replay_steps(data)

    def snapshot(handle, tx):
        return (inspect(peer, handle), read(peer, handle, "A1:D1", [stages[tx]], [formulas]))

    peer.close()
    peer.start(LOAD)
    live = start(peer, data)
    journaled = start(peer, data, "base")
    assert live != journaled
    assert snapshot(live, 0) == snapshot(journaled, 0)
    deltas = []
    for tx, expected in enumerate(steps[:2], 1):
        applied = apply(peer, live, expected)
        assert [c["col"] for c in applied["diff"]["recomputed_dependents"]] == (
            [3, 4] if tx == 1 else [2, 3, 4])
        assert apply(peer, journaled, expected, "commit") == applied
        deltas.append(applied["delta"])
        assert snapshot(live, tx) == snapshot(journaled, tx)
    before = snapshot(live, 2)
    next_result = apply(peer, live, steps[2])
    after = snapshot(live, 3)
    assert snapshot(journaled, 2) == before
    for fail in (True, False):
        peer.restart((base, data, deltas))
        if fail:
            prefix = restore(peer, data, deltas[:1])
            assert snapshot(prefix, 1)[1]["values"][0][1] == stages[0][1]
            apply(peer, prefix, steps[1])
            assert snapshot(prefix, 2) == before
            close(peer, prefix)
        recovered = opened(peer.call("restore", save="restore"), base)
        assert snapshot(recovered, 2) == before
        exact(peer.call("apply", handle=recovered, edits=edits(("A1", "4")), save="defaults"), next_result)
        assert snapshot(recovered, 3) == after
        if fail:
            speculative = opened(peer.call("restore", save="restore"), base)
            assert snapshot(speculative, 2) == before
            peer.call("apply", handle=speculative, edits=edits(("A1", "97")), save="fail", **FIRST)

    first, last = deltas
    for code, raw, descriptor, history in [
        ("BaseMismatch", fixture("precedence.xlsx"), base, deltas),
        ("BaseMismatch", data, {**base, "seed": "1"}, deltas),
        ("BaseMismatch", data, base, [first, {**last, "base_id": "0"*64}]),
        ("ReplayVersion", data, {**base, "version": 2}, deltas),
        ("ReplayVersion", data, base, [first, {**last, "version": 2}]),
        ("ReplaySequence", data, {**base, "tx_id": "1"}, deltas),
        ("ReplaySequence", data, base, [last]),
        ("ReplaySequence", data, base, [first, first]),
        ("ReplaySequence", data, base, [first, {**last, "tx_id": "9007199254740993"}]),
    ]:
        peer.call("restore", file=raw, base=descriptor, deltas=history, error=code)
    assert snapshot(recovered, 3) == after
    close(peer, recovered)


def one_cell():
    names = [
        name("ColumnInput", "'Cost plan'!$A:$A"),
        name("Computed", "1+2"),
        name("Scoped", "'Cost plan'!$A$1"),
        name("Scoped", "'Cost plan'!$A$2", scope=91, hidden=True),
    ]
    xml = ""
    for item in names:
        attrs = ' localSheetId="0" hidden="1"' if item["hidden"] else ""
        xml += f'<definedName name="{item["name"]}"{attrs}>{item["definition"]}</definedName>'
    data = xlsx.rewrite(FIXTURES / "precedence.xlsx", [
        (xlsx.BOOK, 'name="Sheet1" sheetId="1"', 'name="Cost plan" sheetId="91"'),
        (xlsx.BOOK, "</definedNames>", xml + "</definedNames>"),
        (xlsx.FIRST, ('<c r="A1" t="str"><f>&quot;its &quot;&amp;(2&lt;3)&amp;&quot; blue&quot;</f>'
         '<v>its TRUE blue</v></c>'), '<c r="A1"><v>7</v></c>'),
    ]).getvalue()
    return data, {"sheets": [[91, "Cost plan"]], "names": names}


def shadowed_input(peer):
    local = ('<definedName name="GrowthRate" localSheetId="1" hidden="1">'
             '_xlfn.LAMBDA(_xlpm.x,_xlpm.x+1)</definedName>')
    data = xlsx.rewrite(FIXTURES / "revenue-v1.xlsx", [
        (xlsx.BOOK, "</definedNames>", local + "</definedNames>"),
    ]).getvalue()
    book = start(peer, data)
    peer.call("apply", handle=book, edits=edits(("A3", "99"), ("GrowthRate", "8%")),
              error="AmbiguousName", **FIRST)
    read(peer, book, "Assumptions!A3", [[BLANK]])
    read(peer, book, "Assumptions!B1", [[num(.05)]])
    peer.call("resolve", handle=book, ref="growthrate", error="AmbiguousName")
    peer.call("resolve", handle=book, ref="Summary!GrowthRate", error="NonRangeName")
    names = peer.call("inspect", handle=book)["names"]
    matches = [n for n in names if n["name"] == "GrowthRate"]
    assert len(matches) == 2 and all(n["definition"] for n in matches), matches
    assert {(n["scope"], n["hidden"]) for n in matches} == {(None, False), (2, True)}, matches
    close(peer, book)


def refusals(peer):
    shadowed_input(peer)
    data, catalog = one_cell()
    book = start(peer, data)
    other = start(peer)
    assert book != other
    inspect(peer, book, catalog)
    inspect(peer, other)
    peer.call("open", file=b"not xlsx", error="InvalidXlsx", **LOAD)
    peer.call("create", file=data, error="InvalidRequest", **LOAD)
    peer.call("create", seed=9007199254740992, clock_ms="0", error="InvalidRequest")
    peer.call("create", seed="9223372036854775808", clock_ms="0", error="InvalidHost")
    for target in ("A:A", "1:1", "ColumnInput"):
        read(peer, book, target, [[num(7)]], [[None]], 1)
        for batch in [edits((target, "8")), edits(("A1", "99"), (target, "8"))]:
            peer.call("apply", handle=book, edits=batch, error="NotSingleCell", **FIRST)
            read(peer, book, "A1", [[num(7)]])
    for ref, error in [("Absent!A1", "MissingSheet"), ("Scoped", "AmbiguousName"),
                       ("Computed", "NonRangeName"), ("A1+B1", "InvalidReference")]:
        peer.call("resolve", handle=book, ref=ref, error=error)
        peer.call("apply", handle=book, edits=edits(("A1", "55"), (ref, "1")), error=error, **FIRST)
    deep = "=" + "(" * 65 + "1" + ")" * 65
    nested = xlsx.rewrite(FIXTURES / "replay.xlsx", [(xlsx.FIRST, "<f>RAND()</f>", f"<f>{deep[1:]}</f>")])
    peer.call("open", file=nested.getvalue(), error="FormulaNestingExceeded", **LOAD)
    peer.call("apply", handle=book, edits=edits(("A1", "55"), ("B2", deep)),
              error="FormulaNestingExceeded", **FIRST)
    peer.call("apply", handle=book, edits=edits(("A1", "55")), seed="01", clock_ms="0", error="InvalidHost")
    read(peer, book, "'Cost plan'!$A$1", [[num(7)]])
    read(peer, book, "ZZ5", [[BLANK]], [[None]])
    for ref, bounds in [("'Cost plan'!$A$1:B3", (1, 1, 3, 2, "'Cost plan'!$A$1:$B$3")),
                        ("columninput", (1, 1, 1048576, 1, "'Cost plan'!$A$1:$A$1048576")),
                        ("1:1", (1, 1, 1, 16384, "'Cost plan'!$A$1:$XFD$1"))]:
        assert peer.call("resolve", handle=book, ref=ref) == area(91, *bounds)
    apply(peer, book, outcome(data, 1, FIRST, edits(("'Cost plan'!$A$1", "9")),
                              [change(91, 1, 1, num(7), num(9))]))
    exported = start(peer, peer.call("export", handle=book))
    inspect(peer, exported, catalog)
    read(peer, exported, "A1", [[num(9)]])
    close(peer, exported)
    close(peer, book)
    retired = {book, exported}
    for _ in range(4):
        replacement = start(peer)
        assert replacement not in retired and replacement != other
        peer.call("apply", handle=book, edits=edits(("A1", "1")), error="StaleHandle", **FIRST)
        peer.call("close", handle=book, error="StaleHandle")
        read(peer, replacement, "A1", [[BLANK]])
        close(peer, replacement)
        retired.add(replacement)

    wide = {"clock_ms": "9007199254740993", "seed": "9223372036854775807"}
    inputs = edits(("A1", "8%"), ("B1", "=1/0"), ("C1", "TRUE"), ("D1", "café"),
                   ("E1", "=A1*2"), ("A1", "50%"), ("F1", "-0.0"))
    values = [num(.5), ["error", "#DIV/0!"], ["boolean", True], ["text", "café"], num(1), num(-0.)]
    formulas = [None, "=1/0", None, None, "=A1*2", None]
    changes = [change(1, 1, i+1, BLANK, v, formulas[i]) for i, v in enumerate(values)]
    delta = apply(peer, other, outcome(b"", 1, wide, inputs, changes))["delta"]
    read(peer, other, "A1:F1", [values], [formulas])
    twin = restore(peer, b"", [delta])
    read(peer, twin, "1:1", [values], [formulas])
    apply(peer, twin, outcome(b"", 2, FIRST, edits(("B1", "")),
                              [change(1, 1, 2, values[1], BLANK)]))
    read(peer, twin, "B1", [[BLANK]], [[None]])
    read(peer, other, "B1", [[values[1]]], [["=1/0"]])
    close(peer, twin)
    close(peer, other)


def limits(peer):
    handle = start(peer)
    inputs = edits(*[(f"A{i}", str(i)) for i in range(1, 501)])
    peer.call("apply", handle=handle, edits=[*inputs, *edits(("B1", "0"))],
              error="BatchLimitExceeded", **FIRST)
    read(peer, handle, "A1:A500", [[BLANK]]*500)
    changes = [change(1, i, 1, BLANK, num(i)) for i in range(1, 501)]
    apply(peer, handle, outcome(b"", 1, FIRST, inputs, changes))
    read(peer, handle, "A:A", [[num(i)] for i in range(1, 501)], limit=500)
    for limit, end in [(5000, "J"), (10000, "T")]:
        values = [[num(i)] + [BLANK]*(limit//500-1) for i in range(1, 501)]
        read(peer, handle, f"A1:{end}500", values, limit=limit)
        for ref in (f"A1:{end}501", "A1:XFD1048575", "A1:XFD1048576"):
            peer.call("read", handle=handle, ref=ref, limit=limit, formulas=True, error="ReadLimitExceeded")
    peer.call("read", handle=handle, ref="A1:T500", limit=5000, formulas=False, error="ReadLimitExceeded")
    peer.call("read", handle=handle, ref="A:A", limit=499, formulas=False, error="ReadLimitExceeded")
    for limit in (0, 10001):
        peer.call("read", handle=handle, ref="A1", limit=limit, formulas=False, error="InvalidRequest")
    apply(peer, handle, outcome(b"", 2, SECOND, [], []))
    close(peer, handle)


def lookups(peer, answers):
    samples = {"bounded": [], "whole": []}
    files = {k: fixture(f"lookup-{k}.xlsx") for k in samples}
    for run in range(6):
        for key, data in files.items():
            before = time.perf_counter_ns()
            handle = start(peer, data)
            elapsed = (time.perf_counter_ns() - before) / 1e6
            if run:
                samples[key].append(elapsed)
            target = "$A:$B" if key == "whole" else "$A$1:$B$300"
            read(peer, handle, "C1:C300", [[num(2*r)] for r in range(1, 301)],
                 [[f"=VLOOKUP({r},{target},2,FALSE)"] for r in range(1, 301)])
            close(peer, handle)
    print(f"M8 {peer.kind} open+recalc, median of 5 warm runs (ms, including transport):",
          {k: round(statistics.median(v), 3) for k, v in samples.items()})
    stale = xlsx.rewrite(FIXTURES / "lookup-whole.xlsx",
                         [(xlsx.FIRST, "2,FALSE)</f><v>600</v>", "2,FALSE)</f><v>0</v>")])
    handle = start(peer, stale.getvalue())
    read(peer, handle, "C300", [[num(600)]])
    close(peer, handle)
    handle = start(peer)
    inputs = edits(*LOOKUPS.items())
    changes = []
    for ref, value in sorted(LOOKUPS.items(), key=lambda p: (int(p[0][1:]), p[0][0])):
        row, col = int(ref[1:]), ord(ref[0])-64
        formula = value if value.startswith("=") else None
        changes.append(change(1, row, col, BLANK, answers[row-1] if formula else num(int(value)), formula))
    apply(peer, handle, outcome(b"", 1, FIRST, inputs, changes))
    read(peer, handle, "C1:C7", [[v] for v in answers])
    close(peer, handle)
