"""Shared harness for the M12 gate (docs/contracts/m12.md).

The candidate is the M10/M11 Worker build (sheets/worker/dist) run in local workerd through the M10
caller (tests/m10/common.py) and the M11 grid helpers (tests/m11/harness.py). M12 stages the M10 test
entry (tests/m10/trap-entry.mjs) with its own instance hook (tests/m12/patch.mjs), which also reads
the engine's linear memory after every call, so every step can ask for memory and trap counters."""

import contextlib
import json
import os
import shutil
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tests/m10")]
import common as m10  # noqa: E402  (tests/m10/common.py)
from common import (HOST, Observer, Result, Workerd, b, build, contract, ctx, databases, edit, journal, new_workbook,  # noqa: E402,F401
                    readonly, short, stage, tables, unbytes)


def _load_m11():
    """tests/m11/harness.py under its own module name (the steps here import this file as harness)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("m11_harness", ROOT / "tests/m11/harness.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["m11_harness"] = module
    spec.loader.exec_module(module)
    return module


m11 = _load_m11()
sys.path[:0] = [str(HERE)]  # tests/m11/harness.py put its own directory first; this gate's modules win


def load_m11_module(name):
    """A tests/m11 module (which imports its own harness as harness), loaded under m11_<name>."""
    import importlib.util
    saved = sys.modules.get("harness")
    sys.modules["harness"] = m11
    try:
        spec = importlib.util.spec_from_file_location(f"m11_{name}", ROOT / f"tests/m11/{name}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if saved is not None:
            sys.modules["harness"] = saved
EMPTY, GRID_COLS, GRID_ROWS, Grid = m11.EMPTY, m11.GRID_COLS, m11.GRID_ROWS, m11.Grid
M11_LIMITS, M11_METHODS, M11_WRITES = m11.M11_LIMITS, m11.M11_METHODS, m11.M11_WRITES
canonical, cell_ref, check_change, col_name, details = m11.canonical, m11.cell_ref, m11.check_change, m11.col_name, m11.details
grid_ref, quote, read_grid, replay, tx_of = m11.grid_ref, m11.quote, m11.read_grid, m11.replay, m11.tx_of

ADDITIONS = json.loads((HERE / "additions.json").read_text())
M12_METHODS = M11_METHODS + ADDITIONS["methods"]
M12_WRITES = M11_WRITES | set(ADDITIONS["writes"])
M12_LIMITS = {**M11_LIMITS, **ADDITIONS["limits"]}
L = M12_LIMITS
SEED = int(os.environ.get("M12_SEED", "49158621578"))

# Measured bounds (docs/contracts/m12.md §6.3, §10, §14). Local workerd, end to end at the caller.
ENGINE_MEMORY_BOUND = 96 * 1024 * 1024
COLD_OPEN_LOCAL_MS = 850
CHEAP_READ_RATIO = 0.5
CHEAP_FLOOR_MS = 150
LIMIT_EDIT_CEILING_MS = 5000
LIMIT_COLD_CEILING_MS = 10000


class Failures(m11.Failures):
    @contextlib.contextmanager
    def guard(self, label):
        """Run one check group; any exception (a candidate answer missing a field, a refused setup
        call) fails the group, not the whole step."""
        try:
            yield
        except Exception as error:  # noqa: BLE001
            self.append(f"{label}: could not be checked ({type(error).__name__}: {short(str(error), 300)})")

    def report(self, name):
        for failure in self:
            print(f"M12 FAIL {name}: {failure}")
        print(f"M12 {name}: {len(self)} failures")
        return 1 if self else 0


def hooked(directory, *, host=HOST, dist=m10.DIST):
    """Stage the candidate behind the M10 test entry with the M12 instance hook."""
    stage(directory, host=host, trap=True, dist=dist)
    shutil.copy(HERE / "patch.mjs", directory / "patch.mjs")
    return directory


@contextlib.contextmanager
def serving(directory, *, state=None, host=HOST, spec=None, fresh=True):
    """One workerd over the hooked candidate: yields (bridge, server); stops it afterwards."""
    if fresh:
        hooked(directory, host=host)
    server = Workerd(directory, state)
    bridge = server.start()
    bridge.observer = Observer(spec if spec is not None else contract())
    try:
        yield bridge, server
    finally:
        server.stop()


def instance_stats(bridge):
    """The M12 hook's counters (instances, traps, calls, memoryPeak, memoryNow, ...)."""
    raw = bridge.control("stats")
    outcome = raw.get("outcome") if raw.get("settled") == "resolved" else None
    return outcome if isinstance(outcome, dict) else {}


class Book:
    """One hosted workbook, its context and its next request id."""

    def __init__(self, bridge, workbook=None, *, organization="org_alpha", canvas="cv_alpha", create=True, **create_input):
        self.bridge = bridge
        self.id = workbook or new_workbook()
        self.organization, self.canvas = organization, canvas
        self.key = 0
        if create:
            created = self.call("create", dict(create_input))
            if not created.ok:
                raise RuntimeError(f"create: {created.describe()}")

    def ctx(self, **kw):
        return ctx(self.id, organization=kw.pop("organization", self.organization), canvas=kw.pop("canvas", self.canvas), **kw)

    def call(self, method, payload, **kw):
        return self.bridge.call(method, self.ctx(**kw), payload)

    def next_key(self):
        self.key += 1
        return self.key

    def apply(self, edits, **extra):
        return self.call("apply", {"requestId": self.next_key(), "edits": edits, **extra})

    def chunks(self, edits, size=500):
        for at in range(0, len(edits), size):
            done = self.apply(edits[at:at + size])
            if not done.ok:
                raise RuntimeError(f"apply: {done.describe()}")

    def head(self):
        result = self.call("head", {})
        return result.value if result.ok else None

    def grid(self, at=None):
        return read_grid(self.bridge, self.ctx(), at)


def target_ctx(workbook=None, *, organization="org_beta", canvas="cv_beta", role="editor", actor=None, offset=0):
    return ctx(workbook or new_workbook(), organization=organization, canvas=canvas, role=role,
               actor=actor or {"kind": "system", "id": "job_duplicate", "label": "Duplicate"}, offset=offset)


def populated_counts(grid):
    """(cells, formulaCells) of a Grid under m12 §7: an input or a non-General format. A spill
    child (inside an anchor's spill, not the anchor) is populated only by a format of its own: one
    other than General and other than its anchor's (which a viewer may show across the spill)."""
    children = {}
    for (sid, row, col), state in grid.cells.items():
        spill = state[4]
        if spill:
            rows, cols = spill
            children.update({(sid, row + r, col + c): state[2] for r in range(rows) for c in range(cols) if (r, c) != (0, 0)})
    cells = formulas = 0
    for key, (value, formula, fmt, _display, _spill) in grid.cells.items():
        if formula is not None:
            cells += 1
            formulas += 1
        elif key in children:
            cells += fmt not in ("General", children[key])
        elif value != ["blank"] or fmt != "General":
            cells += 1
    return cells, formulas


def timed_cold(directory, state, method, workbook_ctx, payload, *, runs=5):
    """Median and list of first-call times (ms, at the caller) of method after fresh workerd starts."""
    times, outcomes = [], []
    for _ in range(runs):
        server = Workerd(directory, state)
        bridge = server.start()
        try:
            result = bridge.call(method, workbook_ctx, payload)
            times.append(result.ms)
            outcomes.append(result)
        finally:
            server.stop()
    return statistics.median(times), times, outcomes


def csv_bytes(rows):
    def field(text):
        text = str(text)
        return '"' + text.replace('"', '""') + '"' if any(c in text for c in ',"\r\n') else text
    return "\n".join(",".join(field(x) for x in row) for row in rows).encode()


M10_COMMIT = "2d1c16a"


def m10_dist():
    """sheets/worker/dist as the M10 release built it, cached by commit where tests/m11/upgrade.py
    caches it (target/m11-upgrade), so the two gates share one build."""
    import subprocess
    cache = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")) / "m11-upgrade"
    sha = subprocess.run(["git", "rev-parse", M10_COMMIT + "^{commit}"], capture_output=True, text=True, cwd=ROOT,
                         check=True).stdout.strip()
    dist = cache / "dist"
    if (cache / "COMMIT").exists() and (cache / "COMMIT").read_text() == sha and (dist / "sheets.mjs").exists():
        return dist
    source = cache / "src"
    if source.exists():
        subprocess.run(["git", "worktree", "remove", "--force", source], cwd=ROOT)
        shutil.rmtree(source, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=ROOT, check=True)
    subprocess.run(["git", "worktree", "add", "--detach", source, sha], cwd=ROOT, check=True)
    env = {**os.environ, "CARGO_TARGET_DIR": str(cache / "target")}
    worker = source / "sheets/worker"
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=worker, env=env, check=True)
    subprocess.run(["npm", "run", "build"], cwd=worker, env=env, check=True)
    shutil.rmtree(dist, ignore_errors=True)
    shutil.copytree(worker / "dist", dist)
    (cache / "COMMIT").write_text(sha)
    subprocess.run(["git", "worktree", "remove", "--force", source], cwd=ROOT)
    return dist
