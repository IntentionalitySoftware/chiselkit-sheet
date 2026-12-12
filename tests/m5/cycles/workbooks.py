"""Transaction histories for interacting cycles, spill resizing, and keyed volatility."""

import json
from pathlib import Path
import subprocess
import tempfile

from corpus import Case, at
from rules import CIRC, SHEET, _components, addr, batch, draw, freeze, num, op, snapshot, static_graph


def rand_chain(stock):
    seed = 29
    for length in (32, 128):
        writes = {}
        cut = {}
        running = 0.0
        expected = {}
        for row in range(length, 0, -1):
            a = addr(f"B{row}")
            first = draw(seed, 1, a, 1)
            running = first + running
            expected[a] = num(running)
            writes[a] = f"=RAND()+B{row + 1}"
            cut[a] = f"={first!r}+B{row + 1}"
        snap = snapshot(stock, [SHEET], [], cut)[1]
        values = {tuple(c[:3]): c[4] for c in snap["cells"]}
        assert not snap["parse_errors"] and values == expected
        yield Case(f"rand-copy-down/{length}", 3,
                   dict(batches=[batch([op(a, v) for a, v in writes.items()], seed)]), values, [])


def journal_history(stock):
    dest = (903, "Results")
    sheets = [SHEET, dest]
    seed = 0x5ECAFBAD98765432
    anchor = addr("B3", dest[0])
    observer = addr("G3", dest[0])
    array = "=RANDARRAY(1,IFERROR(Sheet1!H1,3))"
    pin = "=IF(TRUE,B3," + array[1:] + ")"
    group1 = (addr("A1"), addr("B1"))
    group2 = (addr("C1"), addr("D1"))
    separate = [group1, group2]
    merged = [group1 + group2]
    dynamic = {addr("H1"), addr("J1")}
    # Executed loops (M9 §7): the merge takes both else-arms, so the merged ring runs;
    # the split keeps group 1 taken and group 2 dormant (an integrity finding only).
    merged_live = set(group1 + group2)
    split_live = set(group1)
    setup = at({
        "A1": "=B1", "B1": "=IF(FALSE,A1,1)", "C1": "=D1", "D1": "=IF(FALSE,C1,1)",
        "H1": "=IFERROR(INDIRECT(I1),4)", "I1": "J1", "J1": "=IFERROR(H1,5)",
    })
    setup.update({anchor: array, observer: "=SUM(B3:E3)"})
    rejected = batch([dict(op="add_sheet", sheet_id=17, name="Provisional"),
                      op(addr("A1"), "8"), op(anchor, "=RAND()"),
                      op(addr("Z2"), "=" + "(" * 65 + "1" + ")" * 65)], 77)
    stages = [
        ("separate", setup, separate, dynamic, 3),
        ("merge", at({"B1": "=IF(FALSE,A1,C1)", "D1": "=IF(FALSE,C1,A1)", "I1": "A1"}),
         merged, merged_live, 4),
        ("reject", None, merged, merged_live, 4),
        ("split", at({"B1": "=IF(TRUE,A1,1)", "D1": "=IF(FALSE,C1,1)"}), separate, split_live, 4),
        ("open", at({"A1": "1"}), [group2], set(), 1),
        ("pin-anchor", {anchor: pin}, [group2], set(), 0),
        ("restore", {anchor: array, addr("I1"): "J1"}, [group2], dynamic, 3),
    ]
    inputs, batches, errors = {}, [], []
    for label, writes, expected_groups, expected_executed, width in stages:
        if writes is None:
            errors.append(len(batches))
            batches.append(rejected)
        else:
            inputs.update(writes)
            ops = [dict(op="add_sheet", sheet_id=dest[0], name=dest[1])] if not batches else []
            batches.append(batch(ops + [op(a, v) for a, v in writes.items()], seed))
        tx = len(batches) - len(errors)
        upstream = {a: v for a, v in inputs.items() if a[0] == SHEET[0]}
        values, groups, closed = freeze(stock, [SHEET], [], upstream)
        assert groups == expected_groups and closed == expected_executed
        for group in groups:
            for a in group:
                assert (values[a] == CIRC) == (a in closed), (label, a)
        if width:
            assert values[addr("H1")] == (CIRC if addr("H1") in closed else num(width))
        draws = [draw(seed, tx, anchor, k) for k in range(1, max(1, width) + 1)]
        literal = "{" + ",".join(map(repr, draws)) + "}"
        source = "=" + literal if width else "=IF(TRUE,B3," + literal + ")"
        original, parsed = snapshot(stock, sheets, [], {a: inputs[a] for a in (anchor, observer)})
        assert not parsed["parse_errors"]
        spill_groups = sorted(_components(static_graph(original, parsed)[0]))
        assert spill_groups == ([] if width else [(anchor,)])
        spill, _, _ = freeze(stock, sheets, [], {anchor: source, observer: inputs[observer]},
                             labels=spill_groups, executed=set() if width else {anchor})
        for offset in range(4):
            address = (anchor[0], anchor[1], anchor[2] + offset)
            expected = num(draws[offset]) if offset < width else None
            if not width and not offset:
                expected = CIRC
            assert spill.get(address) == expected
        yield Case(f"journal/{label}", 3, dict(batches=list(batches)),
                   {**values, **spill}, groups + spill_groups, tuple(errors))


def check_replay(peer, cases, sheets=([1, "Sheet1"], [903, "Results"])):
    def run(path, batches):
        request = dict(db=str(path), load=True, batches=batches)
        return json.loads(subprocess.check_output([peer], input=json.dumps(request) + "\n", text=True))

    def changes(before, after, addresses):
        blank = ["blank"]
        return [(a, before.get(a, blank), after.get(a, blank)) for a in sorted(addresses)]

    def actual_diff(d):
        def entries(key):
            return [((x["sheet_id"], x["row"], x["col"]), x["before"], x["after"]) for x in d[key]]
        return (d["tx_id"], entries("changed_inputs"), entries("recomputed_dependents"))

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "cycles.sqlite"
        diffs, deltas, inputs, before = [], [], {}, {}
        for i, c in enumerate(cases):
            edit = c.request["batches"][-1]
            live = run(path, [edit])
            if i in c.errors:
                assert "FormulaNestingExceeded" in live["diffs"][-1]["Err"], c.label
                assert c.values == before
            else:
                tx = len(deltas) + 1
                deltas.append(dict(tx_id=tx, **edit))
                writes = {(o["sheet_id"], o["row"], o["col"]): o["input"] for o in edit["ops"]
                          if o["op"] == "set"}
                inputs.update(writes)
                moved = {a for a in before.keys() | c.values.keys() if before.get(a) != c.values.get(a)}
                diffs.append((tx, changes(before, c.values, writes),
                              changes(before, c.values, moved - writes.keys())))
            restored = run(path, [])
            for result in (live, restored):
                assert result["sheets"] == list(map(list, sheets)), c.label
                assert result["deltas"] == deltas, c.label
                assert [actual_diff(d["Ok"]) for d in result["diffs"] if "Ok" in d] == diffs, c.label
                assert len(result["diffs"]) == len(diffs) + (result is live and i in c.errors), c.label
                assert {(s, r, col): raw for s, r, col, raw in result["raw"] if raw is not None} == inputs, c.label
                actual = {(v["sheet_id"], v["row"], v["col"]): v["value"] for v in result["cells"]
                          if v["value"] != ["blank"]}
                assert actual == c.values, c.label
            before = c.values
