"""Exercise the referees and real host persistence before loading any candidate."""

import copy
import struct
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import Mock

import cases as c
import export_check as xlsx
from hosts import DEFAULTS, Peer, workerd_tools
from reference import HERE


def rejects(label, check):
    try:
        check()
    except AssertionError:
        return
    raise AssertionError(f"surviving M8 mutant: {label}")


def transport():
    workerd_tools()
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe"
        subprocess.run(["rustc", "--edition=2021", "--test", "-O", HERE / "work-probe.rs",
                        "-o", probe], check=True)
        subprocess.run([probe], check=True)
        module = Path(tmp) / "echo.wasm"
        subprocess.run(["rustc", "--edition=2021", "--crate-type", "cdylib", "--target",
                        "wasm32-unknown-unknown", "-O", HERE / "echo.rs", "-o", module], check=True)
        data = c.fixture("replay.xlsx")
        base = c.base_for(data)
        delta = {"version": 1, "tx_id": "9007199254740993", "base_id": base["id"],
                 "edits": c.edits(("A1", "-0.0")), "clock_ms": "-9007199254740993",
                 "seed": "9223372036854775807"}
        for kind in ("node", "workerd"):
            with Peer(kind, Path(tmp) / kind, module) as peer:
                assert peer.call("open", base=base, file=data, save="base")["base"] == base
                assert peer.call("apply", delta=delta, save="commit")["delta"] == delta
                peer.call("apply", delta={**delta, "seed": "0"}, save="fail")
                records = (base, data, [delta])
                peer.restart(records)
                assert peer.call("restore", save="restore") == {"op": "restore", "base": base, "deltas": [delta]}
                assert peer.call("apply", save="defaults") == {"op": "apply", **DEFAULTS}
                rounded = {**delta, "tx_id": "9007199254740992"}
                rejects("rounded SQLite tx", lambda rounded=rounded: peer.restart((base, data, [rounded])))
                rejects("uncommitted append", lambda: peer.restart((base, data, [delta, delta])))
    print("M8 echo control: Node + workerd DO SQL, rollback, process restart and wide strings OK")


def mutations(answers):
    data = c.fixture("revenue-v2.xlsx")
    initial, final = answers["revenue"][2:]
    good = c.outcome(data, 1, c.SECOND, c.edits(("GrowthRate", "8%")),
                     [c.change(1, 3, 2, c.num(.05), c.num(.08))],
                     [c.change(2, 1, 2, initial, final, c.REVENUE)])
    peer = Mock()
    peer.call.return_value = good
    check = lambda: c.apply(peer, "a", good)
    check()
    for path, bad in [
        (("delta", "base_id"), c.base_for(c.fixture("revenue-v1.xlsx"))["id"]),
        (("delta", "clock_ms"), 1740787200000),
        (("delta", "seed"), "9223372036854775808"),
        (("delta", "version"), 2),
        (("delta", "edits"), c.edits(("B3", "8%"))),
        (("diff", "tx_id"), "2"),
        (("diff", "changed_inputs", 0, "row"), 1),
        (("diff", "recomputed_dependents"), []),
        (("diff", "recomputed_dependents", 0, "after"), initial),
        (("diff", "recomputed_dependents", 0, "formula_hash"), None),
    ]:
        peer.call.return_value = node = copy.deepcopy(good)
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = bad
        rejects(path, check)

    for i, filename in enumerate(xlsx.REVENUE):
        cached, = struct.unpack(">d", bytes.fromhex(answers["revenue"][i*2+1][1]))
        positive = xlsx.positive(c.FIXTURES, filename)
        local_cache = xlsx.REVENUE[filename][2]
        source = xlsx.rewrite(positive, [(xlsx.SECOND, str(local_cache), str(cached))])
        xlsx.check(filename, source, cached)
        rejects("wrong target cache", lambda filename=filename, source=source:
                xlsx.check(filename, source, 0.0))

    _, stages, steps = c.replay_steps(c.fixture("replay.xlsx"))
    first, second = steps[:2]
    peer.call.return_value = copy.deepcopy(first)
    peer.call.return_value["diff"]["recomputed_dependents"].insert(
        0, c.change(1, 1, 2, stages[0][1], stages[1][1], "=RAND()"))
    rejects("unchanged RAND in diff", lambda: c.apply(peer, "a", first))
    peer.call.return_value = copy.deepcopy(second)
    assert peer.call.return_value["diff"]["recomputed_dependents"].pop(0)["col"] == 2
    rejects("changed RAND absent from diff", lambda: c.apply(peer, "a", second))

    before = c.volatile(2, c.SECOND, 3)
    formulas = [[None, "=RAND()", "=NOW()", "=A1+B1"]]
    peer.call.return_value = {"values": [before], "formulas": formulas, "rows": 1, "cols": 4}
    replay = lambda: c.read(peer, "a", "A1:D1", [before], formulas)
    replay()
    for tx, host in ((1, c.SECOND), (2, c.FIRST), (2, DEFAULTS)):
        peer.call.return_value["values"] = [c.volatile(tx, host, 3)]
        rejects("wrong replay evaluation", replay)
    peer.call.return_value.update(values=[before], formulas=[[None]*4])
    rejects("dropped formulas", replay)
    expected = [[c.num(2*i)] for i in range(1, 301)]
    peer.call.return_value = {"values": copy.deepcopy(expected), "rows": 300, "cols": 1}
    lookup = lambda: c.read(peer, "a", "C1:C300", expected)
    lookup()
    peer.call.return_value["values"][-1] = [c.num(598)]
    rejects("last whole-column lookup", lookup)
    peer.call.return_value["values"] = expected
    peer.call.return_value["rows"] = 299
    rejects("clipped dimensions", lookup)
    assert c.num(c.draw(0, 1, (1, 1, 1), 1)) == ["number", "3fc7acbcbcb2fa8c"]
    assert c.change(1, 1, 2, None, None, "=A1+1")["formula_hash"] == "78963ea477c45e2a"
    print("M8 mutation controls: binding, exact diffs, replay, dimensions and lookup answers OK")


def refusals():
    peer = Peer.__new__(Peer)
    peer.send = Mock()
    for code in ("NotSingleCell", "ReadLimitExceeded", "StaleHandle", "ReplaySequence"):
        peer.send.return_value = {"result": {"error": code}}
        check = lambda code=code: peer.call("mutant", error=code)
        check()
        for result in ({"ok": None}, {"error": "InvalidRequest"}, {"error": code, "delta": {}}):
            peer.send.return_value = {"result": result}
            rejects(f"{code} accepted, mistyped or published a delta", check)
    peer.send.return_value = {"result": {"ok": {"rows": 1, "cols": 1, "values": [[c.num(99)]]}}}
    rejects("partial write after refusal", lambda: c.read(peer, "old", "A1", [[c.num(7)]]))


def run(answers):
    xlsx.controls(c.FIXTURES)
    c.one_cell()
    refusals()
    for target in answers.values():
        assert target["lookups"] == [c.num(101), ["error", "#N/A"], c.num(4501), c.num(202),
                                      ["error", "#N/A"], c.num(202), c.num(0)]
        mutations(target)
    transport()
