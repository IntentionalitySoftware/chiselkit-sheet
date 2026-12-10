"""Independent batch allowances. Compute and freeze these during the oracle phase."""

from eligibility_graph import graph_policy
from eligibility_spill import spill_policy


# These are the four historical overwork witnesses INSIDE the new policy.
# They exercise the disclosed fallback path; they cannot grant permission.
CONVERTED = {
    ("chain-with-inactive-backedge", 2): "cycle",
    ("same-footprint-restart", 2): "cycle",
    ("spill-stable-circular-footprint-no-full-restart", 3): "cycle",
    ("cold-chain-65-inactive-backedge", 1): "cycle",
}


def project(prior, batch):
    sheets = prior["sheets"].copy()
    raw = {(s, r, c): text for s, r, c, text, _ in prior["cells"] if text is not None}
    for op in batch["ops"]:
        if op["op"] == "set":
            p = op["sheet_id"], op["row"], op["col"]
            if op["input"]:
                raw[p] = op["input"]
            else:
                raw.pop(p, None)
        else:
            sheets.append([op["sheet_id"], op["name"]])
    return dict(sheets=sheets, cells=[[*p, text, ["blank"]] for p, text in raw.items()])


def allowance(case, i, prior):
    batch = case["batches"][i]
    projected = project(prior, batch)
    affected, cyclic, cone = graph_policy(case, i, prior, projected)
    reasons = set(spill_policy(case, i, prior, projected, affected))
    if cyclic:
        reasons.add("cycle")
    if not reasons <= {"cycle", "spill_shape_change", "spill_overlap"}:
        raise AssertionError(f"unknown policy reasons: {reasons}")
    required = CONVERTED.get((case["name"], i + 1))
    if required and required not in reasons:
        raise AssertionError(f"converted witness lacks independent {required} evidence")
    return dict(reasons=sorted(reasons), required=required, cone=min(cone, batch.get("cone", cone)))
