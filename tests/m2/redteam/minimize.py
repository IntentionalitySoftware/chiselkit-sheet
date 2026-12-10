"""Shrink a generated value divergence, using prebuilt gate adapters, without editing a fixture.

    python3 -B tests/m2/redteam/minimize.py SEED INDEX
"""

import argparse
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate
from redteam.cycle_histories import generated, ref


def first_difference(batches, directory):
    installed = {1}
    for b in batches:
        for op in b["ops"]:
            if op["op"] == "add_sheet":
                installed.add(op["sheet_id"])
            elif op["sheet_id"] not in installed:
                return None
    streams = []
    for name in ("oracle", "candidate"):
        path = directory / name
        gate.run(name, [], [gate.request(b, name == "oracle") for b in batches], path)
        streams.append(list(gate.records(path)))
    for i, (expected, actual) in enumerate(zip(*streams, strict=True)):
        want, got = (gate.indexed(s["state"]) for s in (expected, actual))
        for address in sorted(want.keys() | got.keys()):
            if want.get(address) != got.get(address):
                return i, (address, want.get(address), got.get(address))
    return None


def shrink(sequence, keep):
    width = max(1, len(sequence) // 2)
    while width:
        offset = 0
        while offset < len(sequence):
            proposal = sequence[:offset] + sequence[offset+width:]
            if keep(proposal):
                sequence = proposal
            else:
                offset += width
        width //= 2
    return sequence


def simpler(raw):
    if not raw.startswith("="):
        return ()
    refs = re.findall(r"(?:Sheet1|Blue|Gold)![A-H][1-9]", raw)
    options = ["=0", "=1", *["=" + r for r in refs]]
    for r in refs:
        options.append(f"=ISERROR({r})")
        if "SEQUENCE" in raw:
            options.extend((f"=SEQUENCE(2,1,{r})", f"=SEQUENCE(2,1,IFERROR({r},7))"))
    options.extend("=" + s for s in re.findall(r"(?:IFERROR|ISERROR|N)\([^()]+\)", raw))
    return sorted({s for s in options if len(s) < len(raw)}, key=lambda x: (len(x), x))


def minimize(case, directory):
    batches = case["batches"]
    finding = first_difference(batches, directory)
    if finding is None:
        return None
    i, signature = finding
    batches = batches[:i+1]

    def preserves(proposal):
        found = first_difference(proposal, directory)
        return found is not None and found[1] == signature

    while True:
        previous = batches
        batches = shrink(batches, preserves)
        for j, b in enumerate(batches):
            def replace(ops):
                return batches[:j] + [{**b, "ops": ops}] + batches[j+1:]
            batches = replace(shrink(b["ops"], lambda ops: preserves(replace(ops))))
        j = 0
        while j+1 < len(batches):
            b, c = batches[j:j+2]
            together = {**c, "ops": b["ops"] + c["ops"]}
            proposal = batches[:j] + [together] + batches[j+2:]
            if preserves(proposal):
                batches = proposal
            else:
                j += 1
        for j, b in enumerate(batches):
            for k, op in enumerate(b["ops"]):
                for raw in simpler(op.get("input", "")):
                    ops = b["ops"][:k] + [{**op, "input": raw}] + b["ops"][k+1:]
                    proposal = batches[:j] + [{**b, "ops": ops}] + batches[j+1:]
                    if preserves(proposal):
                        batches = proposal
                        b = batches[j]
                        break
        edits = [op for b in batches for op in b["ops"] if op["op"] == "set"]
        for alias in edits:
            target = alias["input"].removeprefix("=")
            if not re.fullmatch(r"(?:Sheet1|Blue|Gold)![A-H][1-9]", target):
                continue
            name = ref((alias["sheet_id"], alias["row"], alias["col"]))
            if sum(ref((o["sheet_id"], o["row"], o["col"])) == name for o in edits) != 1:
                continue
            proposal = [{**b, "ops": [
                {**o, "input": o["input"].replace(name, target)} if o["op"] == "set" else o
                for o in b["ops"] if o is not alias
            ]} for b in batches]
            if preserves(proposal):
                batches = proposal
                break
        if batches == previous:
            break
    return dict(original_batch=i+1, signature=signature, batches=batches)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=int)
    parser.add_argument("index", type=int)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        print(json.dumps(minimize(generated(args.seed, args.index), Path(tmp)), indent=2))
