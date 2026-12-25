"""M9 P0 invariants that are not single register entries.

* NaN bits never reach a value: UNIQUE and MODE must answer the same for a
  NaN and its sign-flipped twin (x86 and ARM produce NaNs of opposite sign, so
  bit-keyed answers diverge on replay across CPUs, CHIS-83 37ecb68/fcf6d03).
* Spilled elements that are NaN are #NUM! cells, as in Excel.
* Known-good neighbours of the trap and hang fixes stay exact.
* Neighbours of the DAV-118 Excel fixes keep pristine's answer until Excel's is
  established: NPV, XIRR, XNPV and FVSCHEDULE over a union stay #VALUE!, a text
  holiday stays #VALUE! and a real holiday still counts.

Every case runs in its own process with a wall-clock bound, so a trap or a
hang fails that case only. A case past the bound is run once more with the same
bound before it counts as a hang (a loaded runner can delay one call)."""

import json
import os
import resource
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
NATIVE = ROOT / "target/release/m8-native"
HOST = {"clock_ms": "0", "seed": "1"}
NUM = ["error", "#NUM!"]
VALUE = ["error", "#VALUE!"]


def num(bits):
    return ["number", bits]


CASES = [
    # (label, {ref: input}, {ref: expected M2 value})
    ("UNIQUE ignores NaN sign", {
        "A1": "=ROWS(UNIQUE(VSTACK(ACOS({2}),-ACOS({2}))))",
        "A2": "=ROWS(UNIQUE(VSTACK(ACOS({2}),ACOS({2}))))",
        "A3": "=A1=A2"}, {"A3": ["boolean", True]}),
    ("MODE ignores NaN sign", {
        "A1": "=MODE.SNGL(ACOS({2}),-ACOS({2}),3,3)",
        "A2": "=MODE.SNGL(-ACOS({2}),ACOS({2}),3,3)"}, {"A1": NUM, "A2": NUM}),
    ("spilled NaN element is #NUM!", {"A1": "=ACOS({2;0.5})", "B1": "=ISNUMBER(A2)"},
     {"A1": NUM, "B1": ["boolean", True]}),
    ("spilled infinite element is #NUM!", {"A1": "={1E308;1}*10"},
     {"A1": NUM, "A2": num("4024000000000000")}),
    ("signed zero still matches zero", {"A1": "=MATCH(0,VSTACK(ROUND(-0.1,0)),0)"},
     {"A1": num("3ff0000000000000")}),
    ("MULTINOMIAL small", {"A1": "=MULTINOMIAL(2,3)"}, {"A1": num("4024000000000000")}),
    ("FACT at the top of its domain", {"A1": "=FACT(170)>1E306", "A2": "=FACT(171)"},
     {"A1": ["boolean", True], "A2": NUM}),
    ("DAY at Excel's last serial", {"A1": "=DAY(2958465)", "A2": "=YEAR(2958465)"},
     {"A1": num("403f000000000000"), "A2": num("40c3878000000000")}),
    # Neighbours of the inverse-beta domain guard (T.INV/BETA.INV/F.INV at a tiny probability are
    # register entries, Noggin 2026-12-13): the Cauchy case and the two-tailed forms keep answering.
    ("inverse-beta guard neighbours", {"A1": "=T.INV(1E-308,1)", "A2": "=TINV(1E-308,2)",
                                       "A3": "=T.INV.2T(1E-308,2)"},
     {"A1": num("ffc6aa172e512d4a"), "A2": NUM, "A3": NUM}),
    ("FIXED at 127 decimals is still text", {"A1": "=LEN(FIXED(2,127))"},
     {"A1": num("4060200000000000")}),
    # Neighbours of the DAV-118 union fix (irr-union, mirr-union are register entries, CHIS-236).
    # IRR and MIRR alone take a union; the other callers of the financial values helper and NPV
    # keep #VALUE! (Excel's XIRR is reported to refuse a union; NPV and FVSCHEDULE are unchecked).
    # Each row has its plain-range twin, so the #VALUE! cannot come from a broken setup.
    ("only IRR and MIRR take a union", {
        "A1": "=NPV(0.1,(B1:B3,C1))", "A2": "=XIRR((B1:B3,C1),(D1:D3,D4))",
        "A3": "=XNPV(0.1,(B1:B3,C1),(D1:D3,D4))", "A4": "=FVSCHEDULE(1,(E1:E2,E3))",
        "A5": "=NPV(0.1,B1:B3,C1)", "A6": "=XIRR(B1:B4,D1:D4)", "A7": "=FVSCHEDULE(1,E1:E3)",
        "B1": "-100", "B2": "40", "B3": "40", "C1": "30", "B4": "30",
        "D1": "45000", "D2": "45365", "D3": "45730", "D4": "46095", "E1": "0.1", "E2": "0.2", "E3": "0.3"},
     {"A1": VALUE, "A2": VALUE, "A3": VALUE, "A4": VALUE, "A5": num("c01d3ba44ed2b240"),
      "A6": num("3faa6f19943affc2"), "A7": num("3ffb74bc6a7ef9dc")}),
    ("a union through a defined name", [
        {"op": "defineName", "name": "cf", "scope": None, "definition": "=(Sheet1!$B$1:$B$3,Sheet1!$C$1)"},
        {"ref": "B1", "input": "-100"}, {"ref": "B2", "input": "40"}, {"ref": "B3", "input": "40"},
        {"ref": "C1", "input": "30"}, {"ref": "D1", "input": "45000"}, {"ref": "D2", "input": "45365"},
        {"ref": "D3", "input": "45730"}, {"ref": "D4", "input": "46095"},
        {"ref": "A1", "input": "=IRR(cf)"}, {"ref": "A2", "input": "=MIRR(cf,0.1,0.1)"},
        {"ref": "A3", "input": "=NPV(0.1,cf)"}, {"ref": "A4", "input": "=XIRR(cf,D1:D4)"}],
     {"A1": num("3faa6f19943affc0"), "A2": num("3fb1d79d02e0e610"), "A3": VALUE, "A4": VALUE}),
    # Neighbours of the DAV-118 blank-holiday fix (workday-blank-holiday and its siblings are
    # register entries): only an empty cell is skipped; text is still invalid, a date still counts.
    ("a holidays cell that is not empty", {
        "A1": "=WORKDAY(B1,3,C1)", "A2": "=NETWORKDAYS(B1,B1+10,C1)", "A3": "=WORKDAY(B1,3,C2)",
        "A4": "=NETWORKDAYS(B1,B1+10,C2)", "A5": "=WORKDAY.INTL(B1,3,1,C2)",
        "A6": "=NETWORKDAYS.INTL(B1,B1+10,1,C2)", "B1": "45000", "C1": "Holiday", "C2": "45001"},
     {"A1": VALUE, "A2": VALUE, "A3": num("40e5f9c000000000"), "A4": num("401c000000000000"),
      "A5": num("40e5f9c000000000"), "A6": num("401c000000000000")}),
]


def limit():
    gib = 1 << 30
    resource.setrlimit(resource.RLIMIT_AS, (6 * gib, 6 * gib))


def run(kind, inputs, reads, timeout):
    command = [str(NATIVE)] if kind == "native" else ["node", str(ROOT / "tests/m8/node.mjs"), str(MODULE)]
    if isinstance(inputs, dict):
        apply = {"op": "apply", "handle": "{h}", **HOST, "edits": [{"ref": r, "input": t} for r, t in inputs.items()]}
    else:  # entries with structural edits (defineName, addSheet) go through apply2
        apply = {"op": "apply2", "handle": "{h}", **HOST, "entries": inputs, "unbounded": False}
    packets = [{"op": "create", **HOST}, apply]
    packets += [{"op": "read", "handle": "{h}", "ref": ref, "limit": 1, "formulas": False} for ref in reads]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, preexec_fn=limit if kind == "native" else None)
    answers = []
    try:
        handle = None
        for packet in packets:
            request = json.dumps(packet)
            if handle:
                request = request.replace('"{h}"', json.dumps(handle))
            proc.stdin.write(json.dumps({"request": request, "file": []}) + "\n")
            proc.stdin.flush()
            line = _readline(proc, timeout)
            if line is None:
                return f"no answer within {timeout} s (hang)"
            if not line:
                return f"process died (trap): {proc.stderr.read()[-200:].strip()}"
            result = json.loads(line)["result"]
            if "ok" not in result or (isinstance(result["ok"], dict) and result["ok"].get("refused") is not None):
                return f"refused {result}"
            if packet["op"] == "create":
                handle = result["ok"]["handle"]
            elif packet["op"] == "read":
                answers.append(result["ok"]["values"][0][0])
        return answers
    finally:
        proc.kill()
        proc.wait()


def _readline(proc, timeout):
    import selectors
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ)
    ready = selector.select(timeout)
    selector.close()
    return proc.stdout.readline() if ready else None


def main():
    if not (MODULE.is_file() and NATIVE.is_file()):
        raise SystemExit("M9 invariants need the M8 native peer and tier3_xlsx.wasm (scripts/verify-m9.sh builds them)")
    failures = 0
    for kind, timeout in (("native", float(os.environ.get("M9_NATIVE_BOUND", "2"))),
                          ("node", float(os.environ.get("M9_WASM_BOUND", "5")) + 5)):
        for label, inputs, expected in CASES:
            got = run(kind, inputs, list(expected), timeout)
            if isinstance(got, str) and got.endswith("(hang)"):
                again = run(kind, inputs, list(expected), timeout)
                print(f"  ALONE {kind} {label}: {got} on the first run, re-run {again}", flush=True)
                got = again
            want = list(expected.values())
            if got != want:
                failures += 1
                print(f"M9 FAIL {kind} {label}: got {got}, expected {want}")
    print(f"M9 invariants: {failures}/{2 * len(CASES)} cases failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
