"""Same-target refinement, complete exclusion matrix and SQLite promotion."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
CRATES = ROOT / "crates/diff-harness/m5"
OUT = ROOT / "target/m5"
TIERS = ("tier0_calc", "tier1_table", "tier2_finance", "tier3_full")
CALC = set("SUM AVERAGE MIN MAX IF ROUND".split())
TABLE = set("""XLOOKUP INDEX MATCH SUMIFS COUNTIFS FILTER SORT UNIQUE SUMIF COUNTIF
COUNT COUNTA AVERAGEIF AVERAGEIFS VLOOKUP HLOOKUP AND OR NOT IFERROR ABS LEN LEFT
RIGHT MID UPPER LOWER TRIM CONCAT CONCATENATE TEXT FIND SEARCH SUBSTITUTE VALUE
DATE DAY MONTH YEAR EDATE EOMONTH WEEKDAY""".split())

# Each installed lower-tier function gets a live call, including all coupon,
# depreciation and odd-period functions. No candidate output is a golden value.
ARGS = {}
def group(names, args):
    for name in names.split():
        assert name not in ARGS, name
        ARGS[name] = args

group("SUM AVERAGE MIN MAX COUNT COUNTA AND OR CONCAT", "A1:A3")
group("CONCATENATE", 'A1,"/",A3')
group("IF", "A2>0,A1,A3")
group("ROUND", "A1/7,3")
group("XLOOKUP", "A2,A1:A3,B1:B3")
group("INDEX", "A1:B3,2,2")
group("MATCH", "A2,A1:A3,0")
group("SUMIFS AVERAGEIFS", 'B1:B3,A1:A3,">0"')
group("SUMIF AVERAGEIF", 'A1:A3,">0",B1:B3')
group("COUNTIF COUNTIFS", 'A1:A3,">0"')
group("VLOOKUP", "A2,A1:B3,2,FALSE")
group("HLOOKUP", "B1,A1:B3,2,FALSE")
group("FILTER", "B1:B3,A1:A3>0")
group("SORT UNIQUE", "B1:B3")
group("ABS NOT", "A1")
group("IFERROR", "1/0,A1")
group("LEN UPPER LOWER TRIM", '" aBc "')
group("LEFT RIGHT", '"abc",2')
group("MID", '"abcd",2,2')
group("TEXT", 'A1,"0.00"')
group("FIND SEARCH", '"b","abc"')
group("SUBSTITUTE", '"aba","b","c"')
group("VALUE", '"-1.23"')
group("DATE", "2024,2,29")
group("DAY MONTH YEAR WEEKDAY", "45001")
group("EDATE EOMONTH", "45001,2")
group("LET", "v,A1,v+1")
group("LAMBDA", "v,v*2)(A2")
group("NPV", "0.04,A1:A3")
group("IRR", "A1:A3")
group("XIRR", "A1:A3,B1:B3")
group("XNPV", "0.04,A1:A3,B1:B3")
group("MIRR", "A1:A3,0.1,0.12")
group("FV PV PMT", "0.02,12,-20")
group("IPMT PPMT ISPMT", "0.02,2,12,1000")
group("RATE", "12,-100,1000")
group("NPER", "0.02,-100,1000")
group("SLN", "1000,200,10")
group("DB DDB SYD", "1000,200,10,2")
group("VDB", "1000,200,10,1,2")
group("CUMIPMT CUMPRINC", "0.02,12,1000,1,3,0")
group("DOLLARDE DOLLARFR", "1.25,16")
group("NOMINAL EFFECT", "0.04,4")
group("PDURATION", "0.05,100,120")
group("RRI", "12,100,120")
group("FVSCHEDULE", "100,{0.02;0.03}")
group("TBILLEQ TBILLPRICE", "44000,44180,0.04")
group("TBILLYIELD", "44000,44180,96")
group("COUPDAYBS COUPDAYS COUPDAYSNC COUPNCD COUPNUM COUPPCD", "44000,45000,2")
group("DISC INTRATE", "44000,45000,95,100")
group("PRICEDISC", "44000,45000,0.04,100")
group("RECEIVED", "44000,45000,100,0.04")
group("PRICEMAT", "44000,45000,43900,0.04,0.05")
group("YIELDMAT", "44000,45000,43900,0.04,96")
group("YIELDDISC", "44000,45000,96,100")
group("ACCRINT", "43800,43983,44000,0.04,100,2")
group("ACCRINTM", "43800,44000,0.04,100")
group("DURATION MDURATION", "44000,45000,0.04,0.05,2")
group("PRICE", "44000,45000,0.04,0.05,100,2")
group("YIELD", "44000,45000,0.04,96,100,2")
group("ODDFPRICE", "DATE(2020,3,1),DATE(2030,3,1),DATE(2020,1,15),DATE(2021,3,1),0.075,0.07,100,1,2")
group("ODDFYIELD", "DATE(2020,3,1),DATE(2030,3,1),DATE(2020,1,15),DATE(2021,3,1),0.075,96,100,1,2")
group("ODDLPRICE ODDLYIELD", "44900,45000,44800,0.04,0.05,100,2")
group("AMORDEGRC AMORLINC", "1000,43800,44000,200,1,0.15")
ARGS.update(NOW='"Australia/Lord_Howe"', TODAY='"Asia/Kolkata"', INFO='"system"')


class Peer:
    def __init__(self, stack, *cmd):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        stack.callback(self.close)

    def close(self):
        self.p.stdin.close()
        self.p.stdout.close()
        self.p.wait(timeout=15)

    def __call__(self, q):
        self.p.stdin.write(json.dumps(q, separators=(",", ":")) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        assert line, f"peer {self.p.args} terminated: {self.p.poll()}"
        return json.loads(line)


def build(crate, target, *flags):
    lock = ["--locked"] if crate == "referee" else []
    subprocess.run(["cargo", "build", "--release", *lock, "--manifest-path",
                    CRATES / crate / "Cargo.toml", "--target-dir", target, *flags], check=True)


def write(row, col, value, sheet_id=1):
    return dict(op="set", sheet_id=sheet_id, row=row, col=col, input=str(value))


def batch(ops, seed=17):
    return dict(ops=ops, seed=seed, clock_ms=1712345678987)


def scenario(name, x, y, shape, offset, *, forced=False):
    r = offset + 5
    setup = batch([write(1, 1, x), write(2, 1, y), write(3, 1, 150),
                   *[write(i+1, 2, 44000+180*i) for i in range(3)]])
    call = f"{name}({ARGS.get(name, '3' if name == 'MUNIT' else 'A1')})"
    if name in {"RAND", "RANDBETWEEN", "RANDARRAY"}:
        call = f"IF(FALSE,{call},A2)"
    inputs = ["=" + call, "=IF(FALSE," + call + ",A2)", "=IF(A2>0," + call + ",A1)",
              "=SUM(" + call + ",B1)", "=" + call.lower(), "=" + call]
    formula = inputs[0 if forced else shape]
    if shape == 5 and not forced:
        formula = formula.replace("A1", "$A$1")
    # A rejected tx must not install the leading sheet or write, nor consume a tx id.
    return {"batches": [setup, batch([dict(op="add_sheet", sheet_id=37, name="Side"),
                                      write(1, 1, x+y, 37), write(r, 5, formula)], 31),
                        batch([write(2, 1, y+1)], 7)]}


def endpoints(reply):
    return {k: reply[k] for k in ("sheets", "cells")}


def code(error, tier):
    assert "CapabilityNotInstalled" in error and re.search(
        rf"\brequired_tier\s*[:=]\s*{TIERS[tier]}\b", error), (tier, error)


def value_at(reply, row, col):
    return next(c["value"] for c in reply["cells"]
                if (c["sheet_id"], c["row"], c["col"]) == (1, row, col))


def tagged(value):
    return ["number", struct.pack(">d", value).hex()] if isinstance(value, int) else value


def compare(q, name, required, k, oracle, peers, native, zone_oracle=None):
    want = oracle(q)
    if zone_oracle is not None:
        op = q["batches"][1]["ops"][-1]
        address = (op["sheet_id"], op["row"], op["col"])
        cell, = (c for c in want["cells"] if (c["sheet_id"], c["row"], c["col"]) == address)
        cell["value"] = value_at(zone_oracle(q), op["row"], op["col"])
    assert want["cells"] and want["sheets"] == [[1, "Sheet1"], [37, "Side"]]
    if not peers:
        return want
    full = peers[3](q)
    assert endpoints(full) == endpoints(want), (name, "full vs oracle", full, want)
    assert len(full["diffs"]) == len(q["batches"]) and all("Ok" in d for d in full["diffs"]), full
    actual = peers[k](q) if k != 3 else full
    if required <= k:
        assert actual == full, (name, "tier refinement", k, actual, full)
    else:
        assert len(actual["diffs"]) == 3
        code(actual["diffs"][1]["Err"], required)
        accepted = {"batches": q["batches"][::2]}
        clean = peers[3](accepted)
        assert endpoints(clean) == endpoints(oracle(accepted))
        # Compare absolutely everything else, including diff tx IDs and raw inputs.
        normalized = {**actual, "diffs": actual["diffs"][::2]}
        assert normalized == clean, (name, "non-atomic rejection", k, normalized, clean)
        if native:
            formula = q["batches"][1]["ops"][-1]["input"]
            direct = peers[k]({"batches": [{"direct": formula}]})
            code(direct["direct"][0]["Err"], required)
            assert direct["cells"] == direct["raw"] == []
    return want


def manifest(required, path):
    with path.open("rb") as f:
        doc = tomllib.load(f)
    for i, tier in enumerate(TIERS):
        row = doc[tier]
        assert row["xlsx_io"] is (i == 3), tier
        expected = {"*"} if i == 3 else {n for n, t in required.items() if t == i}
        assert set(row["functions"]) == expected and len(row["functions"]) == len(expected), tier


def lexical(oracles, pools):
    for text, tier in [
        ("+ABS(-3)", 1), ("-ABS(-3)", 1),
        ("=_xlfn.XLOOKUP(A2,A1:A3,B1:B3)", 1),
        ("=_xlfn._xlws.FILTER(A1:A3,A1:A3>0)", 1),
        ("=IF(FALSE,rate(12,-100,1000),42)", 2),
        ("=IF(FALSE,BESSELJ(1,1),42)", 3),
        ('="RATE("&"ABS("', 0), ("'=ABS(5)", 0), (" =ABS(5)", 0),
        ("=UNKNOWNM5FN(7)", 0),
    ]:
        q = scenario("SUM", -90, 35, 0, 7)
        q["batches"][1]["ops"][-1]["input"] = text
        for i, (oracle, peers) in enumerate(zip(oracles, pools)):
            for k in range(4):
                compare(q, text, tier, k, oracle, peers, i == 0)
    for text, required in [("=ABS(-3)", 1), ("=SUM(3)", 0)]:
        named = {"names":[["Chosen",text]], "batches":[batch([write(1,1,"=Chosen")])]}
        expected = oracles[0](named)
        assert expected["cells"][0]["value"] == ["number","4008000000000000"]
        for k, peer in enumerate(pools[0]):
            actual = peer(named)
            if k < required:
                code(actual["schema_error"], required)
            else:
                assert endpoints(actual) == expected
    formula = "=7" + "+0"*65
    for peer in pools[0]:
        bad = peer({"batches":[{"direct":formula}, batch([])]})
        assert "FormulaNestingExceeded" in bad["direct"][0]["Err"] and not bad["raw"]


def admission_examples(oracles, pools):
    # Ordered tiers are for real calls, not identifiers in strings or bindings.
    for text, calls, result in [
        ("=IF(FALSE,ABS(-2),NPV(0,4,5))", [0, 1, 2], 9),
        ("=IF(FALSE,NPV(0,4,5),ABS(-2))", [0, 2, 1], 2),
        ("=IF(TRUE,\r\n 7,\n IF(FALSE,SLN(12,0,2),PI()))", [0, 2, 3], 7),
        ("+sLn\t(12,0,2)", [2], 6),
        ("'=_xlfn.NPV(0,2,3)", [], ["text", "=_xlfn.NPV(0,2,3)"]),
        ('=IF(TRUE,"a ""PI("" label",4)', [0], ["text", 'a "PI(" label']),
        ("=LET(PI,4,PI+1)", [2], 5),
        ("=LAMBDA(PI,PI+1)(4)", [2], 5),
        ("=LET(f,LAMBDA(n,n+1),f(4))", [2], 5),
        ("=_xludf.PI(4)", [], ["error", "#NAME?"]),
        ('=IFERROR(INDIRECT("PI()"),9)', [1, 3], 9),
        ('=INDIRECT("A"&2)', [3], 36),
    ]:
        q = scenario("SUM", -90, 35, 0, 7)
        q["batches"][1]["ops"][-1]["input"] = text
        for i, (oracle, peers) in enumerate(zip(oracles, pools)):
            for k in range(4):
                first = next((t for t in calls if t > k), 0)
                want = compare(q, text, first, k, oracle, peers, i == 0)
                assert value_at(want, 12, 5) == tagged(result), (text, want)

    q = scenario("SUM", -90, 35, 0, 7)
    q["batches"][1]["ops"][-1:] = [
        write(12, 5, "=-ABS(-4)"), write(12, 6, "=sLn(12,0,2)"),
        write(13, 5, '=IF(FALSE,PI(),7)'), write(13, 6, '="PI()"'),
        write(12, 5, 11),
    ]
    for oracle, peers in zip(oracles, pools):
        for k, first in enumerate([1, 2, 3, 0]):
            want = compare(q, "ordered block paste", first, k, oracle, peers, False)
            assert [value_at(want, r, c) for r in (12, 13) for c in (5, 6)] == [
                tagged(11), tagged(6), tagged(7), ["text", "PI()"]]


def schema_admission(oracle, peers, financial):
    for names, read, calls, result in [
        ([["Amount", "=3"], ["Payout", "=NPV(0,Amount,5)"]], "=Payout", [2], 8),
        ([["IncByOne", "=LAMBDA(n,n+1)"]], "=IncByOne(5)", [2], 6),
        ([["Budget", "=LET(v,4,LAMBDA(n,n+v)(1))"]], "=Budget", [2], 5),
        ([["Label", '="RATE("']], "=Label", [], ["text", "RATE("]),
        ([["Target", '=INDIRECT("A1")']], "=Target", [3], 6),
        ([["Minimum", "=ABS(-5)"], ["Quoted", "=IF(FALSE,PI(),Minimum)"]],
         "=Quoted", [1, 3], 5),
        *[([["Trial", f"=IF(FALSE,{n.lower()}(1),19)"]], "=Trial", [2], 19)
          for n in financial],
    ]:
        q = {"names": names, "batches": [batch([write(1, 1, 6), write(2, 1, read)])]}
        want = oracle(q)
        assert value_at(want, 2, 1) == tagged(result), (names, want)
        for k, peer in enumerate(peers):
            actual = peer(q)
            missing = next((t for t in calls if t > k), None)
            if missing is not None:
                code(actual["schema_error"], missing)
            else:
                assert endpoints(actual) == want and actual == peers[3](q), (names, k, actual, want)

    for depth in (64, 65):
        q = {"names": [["Total", "=" + "(" * depth + "3" + ")" * depth]],
             "batches": [batch([write(1, 1, "=Total+1")])]}
        want = oracle(q)
        assert value_at(want, 1, 1) == tagged(4)
        for k, peer in enumerate(peers):
            actual = peer(q)
            if depth == 65:
                assert "FormulaNestingExceeded" in actual["schema_error"], (k, actual)
            else:
                assert endpoints(actual) == want, (k, actual, want)


def reference_nesting(oracles, pools):
    # In @A1:(A2), only the left endpoint is intersected. Explicit grouping
    # on each side documents the parse: SUM of the entire range is -54,
    # whereas intersecting the completed range from E12 produces #VALUE!.
    for formula, result, depth in [
        ("=SUM((@A1):(A2))", -54, 4),
        ("=SUM(@(A1:(A2)))", ["error", "#VALUE!"], 5),
        *[("=SUM(" + left + ":" + "(" * n + "A2" + ")" * n + ")", -54, n + 2)
          for left, n in [("A1", 62), ("@A1", 61), ("@A1", 63), ("@A1", 62)]],
    ]:
        q = scenario("SUM", -90, 35, 0, 7)
        q["batches"][1]["ops"][-1]["input"] = formula
        for i, (oracle, peers) in enumerate(zip(oracles, pools)):
            want = oracle(q)
            assert value_at(want, 12, 5) == tagged(result), (formula, want)
            direct_setup = q["batches"][0]
            if i == 0:
                entered = oracle({"batches": [direct_setup, batch([write(9, 5, formula)])]})
            for k, peer in enumerate(peers):
                reply = peer(q)
                outcome = reply["diffs"][1]
                if i == 0:
                    direct = peer({"batches": [direct_setup, {"direct": formula}]})
                if depth <= 64:
                    assert "Ok" in outcome, ("valid reference formula", depth, TIERS[k], outcome)
                    assert endpoints(reply) == want and reply == peers[3](q), (formula, k, reply)
                    if i == 0:
                        assert direct["direct"] == [{"Ok": None}] and endpoints(direct) == entered
                else:
                    assert "FormulaNestingExceeded" in outcome["Err"], (k, outcome)
                    clean = {"batches": q["batches"][::2]}
                    control = peer(clean)
                    assert endpoints(control) == endpoints(oracle(clean))
                    assert {**reply, "diffs": reply["diffs"][::2]} == control, (formula, k)
                    if i == 0:
                        assert "FormulaNestingExceeded" in direct["direct"][0]["Err"]
                        assert endpoints(direct) == endpoints(oracle({"batches": [direct_setup]}))


def promote(q, k, peers):
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "history.db")
        with sqlite3.connect(path) as hold:
            assert hold.execute("pragma journal_mode=wal").fetchone() == ("wal",)
            # Hold a reader on the old state so the live WAL cannot checkpoint away.
            hold.execute("begin")
            hold.execute("select * from sqlite_schema").fetchall()
            live = peers[k]({**q, "db": path})
            accepted = [b for b, d in zip(q["batches"], live["diffs"], strict=True) if "Ok" in d]
            durable = {**live, "diffs":[d for d in live["diffs"] if "Ok" in d]}
            assert live["deltas"] == [{"tx_id":i+1, **b} for i,b in enumerate(accepted)]
            assert Path(path+"-wal").stat().st_size > 32
            with sqlite3.connect(path) as inspect:
                assert inspect.execute("select count(*) from tx").fetchone()[0] == len(accepted)
                assert inspect.execute("select count(*) from op").fetchone()[0] == sum(len(b["ops"]) for b in accepted)
                baseline = inspect.execute("pragma data_version").fetchone()
                for promoted in range(k+1, 4):
                    loaded = peers[promoted]({"db": path, "load": True, "batches": []})
                    assert loaded == durable == peers[promoted]({"batches":accepted}), (k, promoted, loaded, durable)
                    assert baseline == inspect.execute("pragma data_version").fetchone(), "migration wrote to source"


def check_driver(required):
    # Only the scratch manifest changes: moving ABS down must install its
    # implementation; moving ROUND up must now reject the write, atomically.
    with tempfile.TemporaryDirectory(prefix="driver-", dir=OUT) as tmp:
        tmp = Path(tmp)
        for p in ("Cargo.toml", "crates"):
            if (ROOT / p).is_dir():
                shutil.copytree(ROOT / p, tmp / p, ignore=shutil.ignore_patterns("target", "__pycache__"))
            else:
                shutil.copy2(ROOT / p, tmp / p)
        (tmp / "oracle").symlink_to(ROOT / "oracle", target_is_directory=True)
        source = (ROOT / "tiers.toml").read_text()
        # Replace exactly one full string literal in each distinct tier list,
        # preserving the rest of the driver's TOML, including custom fields.
        def move(section, before, after, text):
            pattern = r"(?ms)(^\[" + section + r"\][^\[]*?^\s*functions\s*=\s*\[)([^\]]*)(\])"
            hit = re.search(pattern, text)
            assert hit, f"missing functions array for {section}"
            body, count = re.subn(r"(['\"])"+before+r"\1", '"'+after+'"', hit[2])
            assert count == 1
            return text[:hit.start(2)]+body+text[hit.end(2):]
        source = move(TIERS[0], "ROUND", "ABS", source)
        source = move(TIERS[1], "ABS", "ROUND", source)
        (tmp / "tiers.toml").write_text(source)
        moved = {**required, "ABS": 0, "ROUND": 1}
        manifest(moved, tmp / "tiers.toml")
        target = OUT / "driver-target"
        subprocess.run(["cargo", "build", "--release", "--target-dir", target, "--no-default-features",
                        "--features", TIERS[0], "--manifest-path",
                        tmp / "crates/diff-harness/m5/tier-peer/Cargo.toml"], check=True, cwd=tmp)
        with ExitStack() as stack:
            peer = Peer(stack, target / "release/m5-tier-peer")
            accepted = peer({"batches":[batch([write(1,1,"=ABS(-5)")])]})
            assert accepted["cells"][0]["value"] == ["number","4014000000000000"], accepted
            rejected = peer({"batches":[batch([write(1,1,"=ROUND(2.51,0)")])]})
            code(rejected["diffs"][0]["Err"], 1)
            assert rejected["cells"] == rejected["deltas"] == []


def main():
    if not __debug__:
        raise RuntimeError("tier verification requires Python assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    parser.add_argument("--with-wasm", action="store_true")
    args = parser.parse_args()
    if not args.oracle_only and not (ROOT / "tiers.toml").is_file():
        raise SystemExit("candidate missing: tiers.toml")
    seed = int(os.getenv("M5_SEED", secrets.randbits(62)))
    per_tier = 12500 if os.getenv("M5_DEEP") == "1" else 64
    print(f"M5 refinement seed={seed} generated={4*per_tier} + exhaustive registration sweep", flush=True)
    target = ROOT / "target/m5-referee"
    build("referee", target)
    exe = target / "release/m5-referee"
    names = json.loads(subprocess.check_output([exe, "catalog"]))
    required = {n: 0 if n in CALC else 1 if n in TABLE else 2 if fin or n in ("LET", "LAMBDA") else 3
                for n, fin in names}
    assert len(names) == len(required) == 497
    assert {n for n, t in required.items() if t < 3} == ARGS.keys() - {"NOW","TODAY","INFO"}
    with ExitStack() as stack:
        oracles = [Peer(stack, exe, "oracle")]
        pools = [[]]
        js = OUT / "oracle-js/m5_upstream_wasm.js"
        if not js.is_file():
            from wasm.build import oracle as build_wasm_oracle
            js = build_wasm_oracle()
        assert subprocess.check_output(["node", "-p", "process.versions.tz"], text=True).strip() == "2026e"
        zone_oracle = Peer(stack, "node", HERE / "wasm/oracle.mjs", js, "--jsonl")
        if args.with_wasm:
            oracles.append(zone_oracle)
            pools.append([])
        if not args.oracle_only:
            manifest(required, ROOT / "tiers.toml")
            for tier in TIERS:
                # Each executable links exactly one feature slice, never a union
                # of two tiers under Cargo feature unification.
                native_target = OUT / "native"
                build("tier-peer", native_target, "--no-default-features", "--features", tier)
                binpath = OUT / ("peer-" + tier)
                shutil.copy2(native_target / "release/m5-tier-peer", binpath)
                pools[0].append(Peer(stack, binpath))
                if args.with_wasm:
                    pools[1].append(Peer(stack, "node", HERE / "tier-wasm.mjs", OUT / "wasm" / (tier+".wasm")))
            build("tier-peer", native_target, "--features", "published_default")
            default = Peer(stack, native_target / "release/m5-tier-peer")
            # Under M9 §7 a loop through an untaken arm computes in both semantics, so the
            # cell-keyed M5 RAND draw (historical replay draws in sequence) tells them apart.
            import sys
            sys.path.insert(0, str(HERE / "cycles"))
            from rules import draw, num
            probe = {"batches":[batch([write(1,1,"=IF(TRUE,A1,7)"), write(2,1,"=RAND()"),
                                       write(3,1,'=INFO("system")')]), batch([])]}
            published = default(probe)
            assert published == pools[0][3](probe) and published["cells"][0]["value"] == ["error","#CIRC!"] \
                and published["cells"][1]["value"] == num(draw(17, 2, (1, 2, 1), 1)), (
                "default native build must publish M5 tier3 semantics, not historical replay")
        levels = [sorted(n for n in required if required[n] <= k) for k in range(4)]
        winter = {"batches": [{**batch([write(1, 1, '=TODAY("America/Vancouver")'),
                                        write(2, 1, '=TODAY("america/vancouver")')]),
                               "clock_ms": 1796110200000}]}
        winter_truth = zone_oracle(winter)
        assert [value_at(winter_truth, r, 1) for r in (1, 2)] == [tagged(46357)] * 2
        if pools[0]:
            assert endpoints(pools[0][3](winter)) == endpoints(winter_truth), "native vs pinned ICU: Vancouver"
        def check(k, n, x, y, shape, offset, forced=False):
            q = scenario(n, x, y, shape, offset, forced=forced)
            for i, (oracle, pool) in enumerate(zip(oracles, pools)):
                tz = zone_oracle if i == 0 and n in ("NOW", "TODAY") else None
                want = compare(q, n, required[n], k, oracle, pool, i == 0, tz)
                if forced and required[n] < 3:
                    cell = next(c for c in want["cells"] if (c["sheet_id"],c["row"],c["col"]) == (1,offset+5,5))
                    assert cell["value"][0] != "error", (n, cell)
        lexical(oracles, pools)
        admission_examples(oracles, pools)
        financial = [n for n, fin in names if fin]
        assert len(financial) == 55
        schema_admission(oracles[0], pools[0], financial)
        reference_nesting(oracles, pools)
        for n in sorted(required):
            for k in range(4):
                check(k, n, -90, 35, 0, 7, True)
        generated = subprocess.Popen([exe, "campaign", str(per_tier), str(seed)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            for line in generated.stdout:
                k, index, x, y, shape, offset = json.loads(line)
                # Alternate admitted and arbitrary names, so tier0 gets as much
                # actual evaluation coverage as exclusion coverage.
                options = levels[k] if shape % 2 == 0 else sorted(required)
                try:
                    name = options[index % len(options)]
                    check(k, name, x, y, shape, offset)
                    if pools[0] and k < 3 and shape == 3 and index % 4 == 0:
                        promote(scenario(name, x, y, shape, offset), k, pools[0])
                except (AssertionError, KeyError, StopIteration) as err:
                    answer = repr(err)[:800]
                else:
                    answer = "ok"
                generated.stdin.write(answer.replace("\n", " ")+"\n")
                generated.stdin.flush()
        finally:
            generated.stdin.close()
            generated.stdout.close()
        assert generated.wait() == 0, "refinement proptest failed (see minimized input)"
        if not args.oracle_only:
            for k, n in enumerate(("ROUND", "XLOOKUP", "XIRR")):
                q = scenario(n, -90, 30, 0, 5)
                q["batches"].append(batch([write(1, 3, "=Sheet1!E10*2", 37)]))
                promote(q, k, pools[0])
            if os.getenv("M5_DEEP") == "1":
                check_driver(required)
    print(f"M5 tier {'oracle' if args.oracle_only else 'candidate + all SQLite promotion pairs'} OK: "
          f"497 functions × 4, {4*per_tier} generated, {len(oracles)} target(s)")


if __name__ == "__main__":
    main()
