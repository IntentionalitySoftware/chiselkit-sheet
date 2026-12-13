"""M9 LAMBDA recursion host sweep (Noggin ruling 2026-12-13 on CHIS-88 finding 1, option A).

    python3 -B tests/m9/build.py                      # once: m8-native and tier3_xlsx.wasm
    python3 -B tests/m9/lambda_hosts.py --oracle-only # the sweep's own controls
    python3 -B tests/m9/lambda_hosts.py               # native bisection, then Node, Bun and workerd

Each LAMBDA call costs its parameter count + 1 plus a weight from the body's nesting depth,
against 1,024: a deterministic weighted count, never stack bytes. For every body of the sweep
(the simple body with 2..5 parameters; ABS, IF, LET, MAP, nested-LAMBDA and SUM wrappers around
the recursive call at nesting depths 1..58, the most the M5 nesting limit of 64 admits) this step:

1. bisects the candidate's limit L (the largest n whose f(f,n) computes) on the native session
   host: every probe answers n or #NUM!, never anything else; n = Excel's limit + 1 is #NUM!;
2. requires the simple body to keep exactly Excel's limit (L = limit-1 or limit, i.e. n = limit-1
   computes and n = limit+1 is #NUM!), a nested body never to compute past it, and L never to grow
   with more nesting of the same wrapper;
3. answers n = L-1, L and L+1 as n-1, n and #NUM! on native, Node, Bun and workerd, identical
   everywhere, with a quarter of each JS host's stack already used (tests/m9/stack_eater.mjs):
   the ruling's 25% headroom, measured on each host itself.
"""

import argparse
import shutil
import struct
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import register_check as rc
from verify_round1 import NUM, WRAPPERS, lam, limit, num

sys.path.insert(0, str(rc.ROOT / "tests/m8"))
from hosts import DEFAULTS, NATIVE, Peer, workerd_tools  # noqa: E402

HERE = Path(__file__).resolve().parent
M8 = rc.ROOT / "tests/m8"
HEADROOM = 0.25
# 58 wrappers is the most the M5 nesting limit (64 syntactic levels) admits around this body.
DEPTHS = (1, 2, 4, 8, 16, 32, 58)
HOSTS = ("native", "node", "bun", "workerd")


def bodies():
    out = [(f"simple-p{p}", p, ()) for p in (2, 3, 4, 5)]
    for w in sorted(WRAPPERS):
        out += [(f"{w}x{d}-p2", 2, (w,) * d) for d in DEPTHS]
    out.append(("mixed-p3", 3, tuple(sorted(WRAPPERS)) * 4))
    return out


class Host(Peer):
    """tests/m8/hosts.py's Peer, with the JS hosts' calls made under HEADROOM of used stack."""

    def __init__(self, kind, directory, fraction=HEADROOM):
        ExitStack.__init__(self)
        self.kind = kind
        self.directory = directory
        directory.mkdir()
        self.state = directory / "storage"
        if kind == "workerd":
            workerd_tools()
            shutil.copyfile(rc.MODULE, directory / "facade.wasm")
            (directory / "bundle.json").write_text("{}")
            worker = (M8 / "worker.mjs").read_text()
            line = "this.call = sessions(module);"
            assert worker.count(line) == 1, "tests/m8/worker.mjs no longer builds its session call as expected"
            eater = (HERE / "stack_eater.mjs").read_text()
            (directory / "worker.mjs").write_text("\n".join([
                (M8 / "abi.mjs").read_text(), eater,
                worker.replace(line, f"this.call = eaten(sessions(module), {fraction});")]))
        else:
            js = [HERE / "lambda_host.mjs", rc.MODULE, str(fraction)]
            self.command = {"native": [NATIVE], "node": ["node", *js], "bun": ["bun", *js]}[kind]
        self.start({"clock_ms": "0", "seed": "0"})


def value(v):
    if v == NUM:
        return "#NUM!"
    if isinstance(v, list) and v[0] == "number":
        return struct.unpack(">d", bytes.fromhex(v[1]))[0]
    return str(v)[:80]


def probe(params, wraps, n):
    kind, cells = rc.session("native", {"cells": {}, "formula": lam(params, n, wraps)}, {"A1": None})
    if kind != "ok":
        return kind
    got = cells.get("A1", rc.BLANK)
    return "computes" if got == num(n) else "num" if got == NUM else f"answers {value(got)}"


def bisect(body):
    """The candidate's limit L on native, or a problem string."""
    _, params, wraps = body
    top = limit(params)
    past = probe(params, wraps, top + 1)
    if past != "num":
        return None, f"n = Excel's limit + 1 = {top + 1}: {past}, expected #NUM!"
    first = probe(params, wraps, 0)
    if first != "computes":
        return None, f"n = 0: {first}"
    lo, hi = 0, top + 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        got = probe(params, wraps, mid)
        if got == "computes":
            lo = mid
        elif got == "num":
            hi = mid
        else:
            return None, f"n = {mid}: {got}"
    return lo, None


def sweep_hosts(limits, hosts):
    """n = L-1, L, L+1 for every body on every host: [(host, body, problem)]."""
    problems = []
    for kind in hosts:
        with tempfile.TemporaryDirectory() as tmp:
            peer, restarts = None, 0
            for name, params, wraps in bodies():
                top = limits.get(name)
                if top is None:
                    continue
                ns = [n for n in (top - 1, top, top + 1) if n >= 0]
                want = [num(n) if n <= top else NUM for n in ns]
                try:
                    if peer is None:
                        peer = Host(kind, Path(tmp) / f"{kind}-{restarts}").__enter__()
                    handle = peer.call("create", **DEFAULTS)["handle"]
                    peer.call("apply", handle=handle, **DEFAULTS,
                              edits=[{"ref": f"A{i}", "input": lam(params, n, wraps)} for i, n in enumerate(ns, 1)])
                    got = [row[0] for row in peer.call("read", handle=handle, ref=f"A1:A{len(ns)}", limit=10,
                                                       formulas=False)["values"]]
                    peer.call("close", handle=handle)
                except Exception as died:  # the host process or the Worker died, or a call was refused
                    what = "refused" if "'error'" in str(died) else "trap"
                    problems.append((kind, name, f"{what} at n = {ns}: {' '.join(str(died).split())[:200]}"))
                    if peer is not None:
                        try:
                            peer.__exit__(None, None, None)
                        except Exception:
                            pass
                    peer, restarts = None, restarts + 1
                    continue
                if got != want:
                    problems.append((kind, name, f"n = {ns}: got {[value(v) for v in got]}, "
                                                 f"expected {[value(v) for v in want]}"))
            if peer is not None:
                peer.__exit__(None, None, None)
        print(f"M9 LAMBDA hosts: {kind} done ({sum(1 for p in problems if p[0] == kind)} problems)", flush=True)
    return problems


def grade_limits(limits):
    problems = []
    for name, params, wraps in bodies():
        L = limits[name]
        if not wraps and L not in (limit(params) - 1, limit(params)):
            problems.append(("native", name, f"limit n = {L}, expected Excel's {limit(params) - 1} or {limit(params)}"))
    for w in WRAPPERS:
        chain = [(d, limits[f"{w}x{d}-p2"]) for d in DEPTHS]
        for (d1, l1), (d2, l2) in zip(chain, chain[1:]):
            if l2 > l1:
                problems.append(("native", f"{w}x{d2}-p2", f"limit n = {l2} grows past {l1} at depth {d1}"))
    return problems


def controls():
    names = [b[0] for b in bodies()]
    assert len(names) == len(set(names)) == 4 + len(WRAPPERS) * len(DEPTHS) + 1
    simple = {f"simple-p{p}": limit(p) - 1 for p in (2, 3, 4, 5)}
    nested = {f"{w}x{d}-p2": max(0, 340 - 5 * d) for w in WRAPPERS for d in DEPTHS}
    good = {**simple, **nested, "mixed-p3": 10}
    assert grade_limits(good) == []
    assert grade_limits({**good, "simple-p2": 339}) and grade_limits({**good, "simple-p3": 257})
    assert grade_limits({**good, "absx8-p2": 339})
    assert Host.__mro__[1] is Peer and (HERE / "stack_eater.mjs").is_file()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--oracle-only", action="store_true")
    p.add_argument("--hosts", default=",".join(HOSTS))
    args = p.parse_args()
    controls()
    if args.oracle_only:
        print(f"M9 LAMBDA host-sweep controls OK ({len(bodies())} bodies, hosts {args.hosts}, headroom {HEADROOM:.0%})")
        return 0
    with ThreadPoolExecutor(rc.WORKERS) as pool:
        found = dict(zip((b[0] for b in bodies()), pool.map(bisect, bodies())))
    problems = [("native", name, why) for name, (_, why) in found.items() if why]
    limits = {name: L for name, (L, _) in found.items() if L is not None}
    print("M9 LAMBDA limits (native): " + ", ".join(f"{k}={v}" for k, v in limits.items()), flush=True)
    if len(limits) == len(found):
        problems += grade_limits(limits)
    problems += sweep_hosts(limits, args.hosts.split(","))
    for host, name, why in problems:
        print(f"FAIL {host} {name}: {why}", flush=True)
    print(f"M9 LAMBDA hosts: {len(problems)} problems ({len(bodies())} bodies; {args.hosts}; headroom {HEADROOM:.0%})",
          flush=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
