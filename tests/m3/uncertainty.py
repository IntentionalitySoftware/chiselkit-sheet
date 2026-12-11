"""Hand-labelled exact/decline histories. Values come from the pristine oracle."""

from claims import Claim, Qualified
from gate import check, run, wire
from integrity import CYCLE
from lineage import Referee, proof
from redteam_lineage import flag, tag


A, B, C, D, E = ((1, 1, c) for c in range(1, 6))
NAMES = ("decline-cycle-and-recover", "decline-indirect-target", "decline-offset-target")


def freeze_uncertainty(name, oracle):
    cycle_history = name == NAMES[0]
    if cycle_history:
        # The probe must not replay RAND. B and D form a possible SCC; E
        # reaches it, but does not belong to it. Tx 2 makes the branch exact.
        writes = [[(A, "1"), (B, "=IF(RAND()+A1>0,C1,D1)"), (C, "37"), (D, "=B1"), (E, "=D1")],
                  [(B, "=IF(A1>0,C1,D1)")], [(A, "-1")]]
        targets = [B, E, C]
        minimum, cover = {A}, {A, C, D}
        flags = [[{**flag(CYCLE, B, D), "certainty": "possible"}], [], [flag(CYCLE, B, D)]]
        values = [37, 37, "#CIRC!"]
    else:
        # RAND is strictly less than 2, so the actual selected address is
        # independently witnessed regardless of oracle/candidate RNG streams.
        indirect = name == "decline-indirect-target"
        formula = '=INDIRECT(IF(RAND()<2,"A1","C1"))' if indirect else "=OFFSET(A1,0,IF(RAND()<2,2,0))"
        selected = A if indirect else C
        writes = [[(A, "7"), (B, formula), (C, "13")], [(selected, "=B1")]]
        targets = [B]
        minimum, cover = set(), {selected}
        flags = [[], [{**flag(CYCLE, B, selected), "certainty": "possible"}]]
        values = [7 if indirect else 13, "#CIRC!"]
    scenario = dict(sheets=[[1, "Sheet1"]], names=[], steps=[
        dict(cells=[[*addr, raw] for addr, raw in edits], targets=targets) for edits in writes])
    result, stamps = [], {}
    for i, (snap, edits) in enumerate(zip(run(oracle, scenario), writes, strict=True)):
        stamps.update((address, i + 1) for address, _ in edits)
        ref = Referee(scenario, snap)
        check(not snap["parse_errors"] and ref.cell(B)[1] == tag(values[i]),
              f"{name} tx {i+1}: upstream did not witness {values[i]} at B1")
        qualified = Qualified(ref, stamps.copy(), B, minimum, minimum, cover)
        ps = [Claim(target, None, qualified) if not cycle_history or (i == 0 and target != C)
              else wire(proof(ref, target, stamps)) for target in targets]
        result.append((ps, wire(flags[i])))
    return scenario, result
