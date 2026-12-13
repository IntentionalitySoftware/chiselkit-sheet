"""Exercise the installed evaluator directly: the production facade sets its own limits."""

import json
import subprocess

from rules import CIRC, SHEET, addr, batch, build_stock, draw, freeze, num, op, snapshot

# Loops entered at different logical depths (M9 §7): each chain of length k leads into a
# two-cell loop that is live (Z1=1) or switch-dormant (Z2=0); the rings are 151-cell
# static SCCs, one taken and one dormant. The expected pins come from the executed-read
# walker alone, so every evaluator budget, thread stack, profile and target must agree.
ENTRIES = (("G", 1, "Z1"), ("H", 40, "Z1"), ("I", 200, "Z1"), ("J", 40, "Z2"))
RINGS = (("K", "Z2"), ("L", "Z1"))
RING = 150


def entered(writes):
    pins = set()
    for column, k, switch in ENTRIES:
        for r in range(1, k + 1):
            writes[addr(f"{column}{r}")] = f"={column}{r + 1}"
        writes[addr(f"{column}{k + 1}")] = f"=IF({switch}=1,{column}{k + 2},5)"
        writes[addr(f"{column}{k + 2}")] = f"={column}{k + 1}*2"
        if switch == "Z1":
            pins |= {addr(f"{column}{k + 1}"), addr(f"{column}{k + 2}")}
    for column, switch in RINGS:
        for r in range(1, RING + 1):
            writes[addr(f"{column}{r}")] = f"={column}{r + 1}"
        writes[addr(f"{column}{RING + 1}")] = f"=IF({switch}=1,{column}1,9)"
        if switch == "Z1":
            pins |= {addr(f"{column}{r}") for r in range(1, RING + 2)}
    writes[addr("Z1")], writes[addr("Z2")] = "1", "0"
    return pins


def truth(stock):
    writes = {
        addr("A1"): '=IFERROR(INDIRECT("B1"),9)',
        addr("B1"): '=IFERROR(INDIRECT("B1"),INDIRECT("C1")+INDIRECT("A1"))',
        addr("C1"): "=1+1",
        addr("D1"): "=IFERROR(A1,11)",
        addr("A2"): '=IFERROR(INDIRECT("A2"),B2)',
        addr("B2"): '=IFERROR(INDIRECT("A2"),7)',
    }
    dynamic = {addr(a) for a in ("A1", "B1", "A2")}
    pins = entered(writes)
    values, groups, executed = freeze(
        stock, [SHEET], [], writes,
        reverse_members={addr(a) for a in ("A1", "B1", "A2", "B2")} | pins)
    assert len(groups) == len(ENTRIES) + len(RINGS) and executed == dynamic | pins
    assert values[addr("A1")] == CIRC and values[addr("D1")] == num(11)
    assert values[addr("B2")] == num(7)
    for column, k, switch in ENTRIES:
        live = switch == "Z1"
        assert values[addr(f"{column}1")] == (CIRC if live else num(5))
        assert values[addr(f"{column}{k + 2}")] == (CIRC if live else num(10))
    assert values[addr("K1")] == num(9) and values[addr("L1")] == CIRC

    cut = {}
    for row in range(1, 17):
        a = addr(f"E{row}")
        writes[a] = f"=RAND()+E{row+1}+RAND()"
        first, second = (draw(29, 1, a, k) for k in (1, 2))
        cut[a] = f"={first!r}+E{row+1}+{second!r}"
    _, oracle = snapshot(stock, [SHEET], [], cut)
    assert not oracle["parse_errors"]
    values.update({tuple(c[:3]): c[4] for c in oracle["cells"]})
    assert values.keys() == writes.keys()
    return [[r, c, v] for (_, r, c), v in writes.items()], values, groups


def case(stock):
    """The same workbook as an M5 fixture: native debug/release and every WASM tier grade it."""
    from corpus import Case
    writes, values, groups = truth(stock)
    request = dict(batches=[batch([op((1, r, c), raw) for r, c, raw in writes], seed=29)])
    return Case("depth-sweep/workbook", 3, request, values, groups)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("depth sweep requires Python assertions")
    from run import build
    writes, expected, _ = truth(build_stock("debug", "oracle"))
    print(f"M5 depth referee: {len(expected)} cells frozen by logical reads and pristine arithmetic",
          flush=True)
    if args.oracle_only:
        return
    failures = []
    for profile in ("debug", "release"):
        exe = build("depth", profile)
        lines = subprocess.check_output([exe], input=json.dumps(writes), text=True).splitlines()
        seen = set()
        for line in lines:
            mib, depth, stack, cells = json.loads(line)
            assert (mib, depth, stack) not in seen
            seen.add((mib, depth, stack))
            actual = {tuple(a): v for *a, v in cells}
            assert len(actual) == len(cells)
            wrong = [(a, actual.get(a), expected.get(a))
                     for a in sorted(actual.keys() | expected.keys())
                     if actual.get(a) != expected.get(a)]
            if wrong:
                failures.append(f"{profile} stack={mib}MiB depth={depth} bytes={stack}: "
                                f"{len(wrong)} wrong, first={wrong[0]}, last={wrong[-1]}")
        assert len(seen) == 18
    if failures:
        raise AssertionError("\n" + "\n".join(failures))
    print("M5 depth sweep OK (9 evaluator budgets × 2 thread stacks × debug/release)")


if __name__ == "__main__":
    main()
