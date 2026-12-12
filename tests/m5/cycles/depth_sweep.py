"""Exercise the installed evaluator directly: the production facade sets its own limits."""

import json
import subprocess

from rules import CIRC, SHEET, addr, build_stock, draw, freeze, num, snapshot
from run import build


def truth(stock):
    writes = {
        addr("A1"): '=IFERROR(INDIRECT("B1"),9)',
        addr("B1"): '=IFERROR(INDIRECT("B1"),INDIRECT("C1")+INDIRECT("A1"))',
        addr("C1"): "=1+1",
        addr("D1"): "=IFERROR(A1,11)",
        addr("A2"): '=IFERROR(INDIRECT("A2"),B2)',
        addr("B2"): '=IFERROR(INDIRECT("A2"),7)',
    }
    values, groups, dynamic = freeze(
        stock, [SHEET], [], writes, dynamic=True,
        reverse_members={addr(a) for a in ("A1", "B1", "A2", "B2")})
    assert groups == [] and dynamic == {addr(a) for a in ("A1", "B1", "A2")}
    assert values[addr("A1")] == CIRC and values[addr("D1")] == num(11)
    assert values[addr("B2")] == num(7)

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
    return [[r, c, v] for (_, r, c), v in writes.items()], values


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("depth sweep requires Python assertions")
    writes, expected = truth(build_stock("debug", "oracle"))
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
        assert len(seen) == 14
    if failures:
        raise AssertionError("\n" + "\n".join(failures))
    print("M5 depth sweep OK (7 evaluator budgets × 2 thread stacks × debug/release)")


if __name__ == "__main__":
    main()
