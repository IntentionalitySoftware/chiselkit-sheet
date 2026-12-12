"""Same-target M5 pristine peers, never the candidate or its export caches."""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
M5 = ROOT / "tests/m5"
sys.path.insert(0, str(M5 / "wasm"))
import build

LOOKUPS = {
    "A1": "11", "B1": "101", "A3": "11", "B3": "303", "B2": "202",
    "A4501": "44", "B4501": "4501",
    "C1": "=VLOOKUP(11,$A:$B,2,FALSE)",
    "C2": "=VLOOKUP(12,$A:$B,2,FALSE)",
    "C3": "=VLOOKUP(44,$A:$B,2,FALSE)",
    "C4": "=VLOOKUP(0,$A:$B,2,FALSE)",
    "C5": '=VLOOKUP("",$A:$B,2,FALSE)',
    "C6": "=VLOOKUP(E1,$A:$B,2,FALSE)",
    "C7": "=VLOOKUP(0,$F:$G,2,FALSE)",
}


def request(edits):
    ops = [{"op": "set", "sheet_id": 1, "row": int(ref[1:]), "col": ord(ref[0]) - 64, "input": value}
           for ref, value in edits.items()]
    return {"batches": [{"ops": ops, "clock_ms": 0, "seed": 0}]}


def evaluate(command):
    cases = [request({"A1": str(revenue), "B1": rate, "C1": "=A1*(1+B1)^3"})
             for revenue in (1000, 2000) for rate in ("5%", "8%")]
    cases.append(request(LOOKUPS))
    raw = subprocess.check_output(command, text=True, cwd=ROOT, timeout=120,
                                  input="".join(json.dumps(q) + "\n" for q in cases))
    answers = []
    for line in raw.splitlines():
        cells = json.loads(line)["cells"]
        answers.append([c["value"] for c in cells if c["col"] == 3])
    assert list(map(len, answers)) == [1, 1, 1, 1, 7]
    return {"revenue": [v[0] for v in answers[:4]], "lookups": answers[-1]}


def pristine():
    manifest = ROOT / "crates/diff-harness/m5/referee/Cargo.toml"
    target = ROOT / "target/m5-referee"
    build.cmd("cargo", "build", "--locked", "--release", "--manifest-path", manifest,
              "--target-dir", target)
    native = evaluate([target / "release/m5-referee", "oracle"])
    wasm = evaluate(["node", M5 / "wasm/oracle.mjs", build.oracle(), "--jsonl"])
    return {"native": native, "wasm": wasm}


if __name__ == "__main__":
    print(json.dumps(pristine(), indent=2))
