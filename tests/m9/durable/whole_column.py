"""M9 §6.6 bounded whole-column MATCH: INDEX(A:A,MATCH(x,A:A,0)) costs no more
memory than its bounded twin (+16 MiB, as M8 allows VLOOKUP) on the production
session WASM and on the hosted Worker in workerd (CHIS-81 F3: 183 MiB for a
17-cell book; 333-513 MiB for an M8 restore)."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from common import HERE, ROOT, Failures, build, call, generate, server, stage, stats

MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
SLACK = 16 * 2**20
CEILING = 96 * 2**20
TWO = ["number", "4000000000000000"]
SPEC = json.loads((HERE / "whole.app.facade.json").read_text())


def session(formula):
    edits = [{"ref": f"A{i}", "input": str(i)} for i in range(1, 11)] + [{"ref": "B1", "input": formula}]
    out = subprocess.run(["node", HERE / "memory.mjs", MODULE, json.dumps(edits), "B1"], capture_output=True,
                         text=True, timeout=300)
    if out.returncode:
        return None, f"exit {out.returncode}: {out.stderr[-200:]}"
    result = json.loads(out.stdout)
    return result["value"], result["bytes"]


def hosted(directory, which):
    book = json.loads((HERE / f"{which}.book.json").read_text())
    assert generate(directory, book, SPEC)[0] == 0
    stage(directory)
    with server(directory, directory / f"state-{which}") as url:
        status, body, _ = call(url, "read_pick", {})
        memory = stats(url)["memory_bytes"]
    picked = body["result"]["structuredContent"]["picked"] if status == 200 else f"HTTP {status}"
    return picked, memory


def main():
    failures = Failures()
    build()
    print("==> production session WASM on Node")
    bounded = session("=INDEX(A1:A10,MATCH(2,A1:A10,0))")
    for formula in ("=INDEX(A:A,MATCH(2,A:A,0))", "=MATCH(2,A:A,0)+INDEX(A:A,2)-2"):
        value, memory = session(formula)
        shown = f"{memory / 2**20:.0f} MiB" if isinstance(memory, int) else memory
        print(f"M9 whole-column {formula}: {value}, {shown}")
        failures.expect(f"{formula} value", value, TWO)
        failures.check(f"{formula} memory within the bounded twin + 16 MiB",
                       isinstance(memory, int) and isinstance(bounded[1], int) and memory <= bounded[1] + SLACK,
                       f"{memory} vs bounded {bounded[1]}")
    print("==> hosted Worker in workerd")
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        twin = hosted(directory, "bounded")
        whole = hosted(directory, "whole")
    print(f"M9 whole-column hosted: bounded {twin[1] / 2**20:.0f} MiB, whole {whole[1] / 2**20:.0f} MiB")
    failures.expect("hosted bounded twin value", twin[0], TWO)
    failures.expect("hosted whole-column value", whole[0], TWO)
    failures.check("hosted whole-column memory within the twin + 16 MiB and 96 MiB",
                   whole[1] <= twin[1] + SLACK and whole[1] <= CEILING, f"{whole[1] / 2**20:.0f} MiB")
    return failures.report("whole-column")


if __name__ == "__main__":
    sys.exit(main())
