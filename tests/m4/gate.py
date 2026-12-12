"""Freeze the entire oracle campaign before compiling or starting the candidate."""

import argparse
import contextlib
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory

from fixtures import cases
from referee import (budget_error, catalogue, check, compact_diff, declared_replay, direct,
                     parse, patch_plan, reference, semantic, undeclared, wire)


ROOT = Path(__file__).resolve().parents[2]
TARGET = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()
ENV = {**os.environ, "CARGO_TARGET_DIR": str(TARGET)}
CRATES = ROOT / "crates/diff-harness/m4"
PROFILE = os.environ.get("M4_PROFILE", "release")
if PROFILE not in ("debug", "release"):
    raise ValueError("M4_PROFILE must be debug or release")
PROFILE_ARGS = ["--release"] if PROFILE == "release" else []


def build(role):
    subprocess.run(["cargo", "build", *PROFILE_ARGS, "--manifest-path", CRATES / role / "Cargo.toml"],
                   check=True, env=ENV)
    return built_executable(role)


def built_executable(role):
    return (TARGET / PROFILE / ("m4-" + role)).resolve(strict=True)


def count_tokens(transcript):
    subprocess.run(["cargo", "test", *PROFILE_ARGS, "--locked", "--manifest-path",
                    CRATES / "tokens/Cargo.toml", "--", "--nocapture"], check=True,
                   env={**ENV, "M4_TRANSCRIPT": str(transcript)})


def prepare(root, seed, deep):
    subprocess.run([ROOT / "scripts/generate-m3-fixtures.py", "--check"], check=True)
    subprocess.run(["cargo", "test", *PROFILE_ARGS, "--manifest-path", CRATES / "oracle/Cargo.toml"],
                   check=True, env=ENV)
    oracle = build("oracle")
    ids = []
    broad = 0
    with (root / "feasibility").open("w") as counts:
        for case, model, labels in cases(seed, variants=8 if deep else 1):
            book = {k: model[k] for k in ("cells", "sheets", "names")}
            rows = book["cells"]
            check(len(rows) == len({tuple(row[:3]) for row in rows}) >= 10_000, f"{case}: bad size")
            case_seed = int.from_bytes(hashlib.sha256(f"{seed}/{case}".encode()).digest(), "big")
            plan = patch_plan(book, labels, case_seed)
            scenario = {**book, "batches": [direct(batch) for batch in plan]}
            completed = subprocess.run([oracle], input=wire(scenario), text=True, encoding="utf-8",
                                       stdout=subprocess.PIPE, check=True)
            snaps = [parse(line) for line in completed.stdout.splitlines()]
            check(len(snaps) == 1 + len(plan) and snaps[0]["errors"] == 0, f"{case}: oracle load")
            declared, replay = declared_replay(book, plan)
            replay_oracle = subprocess.run([oracle], input=wire({**declared, "batches": [direct(b) for b in replay]}),
                                           text=True, encoding="utf-8", stdout=subprocess.PIPE, check=True)
            check(snaps == [parse(line) for line in replay_oracle.stdout.splitlines()],
                  f"{case}: adding declarations changed an upstream state or moved endpoint")
            expect = reference(book, labels)
            first_diff = compact_diff(2, snaps[1]["moved"], expect)
            check(first_diff["k"][0] and snaps[1]["errors"] == 0, f"{case}: triple has no numeric signal or creates errors")
            check(isinstance(first_diff["k"][1], str), f"{case}: triple did not return numeric KPIs")
            broad += first_diff["other"][0] >= 1000
            check(snaps[2]["state"] == snaps[1]["state"] and not snaps[2]["moved"], f"{case}: no-op")
            for label, names in ((case, book["names"]), (case+"-declared", declared["names"])):
                for kind, obj in (("digest", {**expect, "n": names}), ("triple", first_diff)):
                    print(wire([label, kind, wire(obj)]), file=counts)
            check(case not in ids, "repeated case")
            ids.append(case)
            (root / case).write_text(wire([book, expect, plan, snaps]), encoding="utf-8")
            print(f"{case}: oracle OK; {len(rows)} cells, triple moved "
                  f"{len(first_diff['k'][0])} KPIs + {first_diff['other'][0]} other outputs", flush=True)
    check(len(ids) == 10 * (9 if deep else 2), "incomplete campaign")
    check(broad >= len(ids) // 2, "three-assumption edits no longer exercise large dependent sets")
    count_tokens(root / "feasibility")
    print(f"M4 oracle OK: {len(ids)} books; reference wire fits (not candidate measurements)", flush=True)
    return ids


@contextlib.contextmanager
def session(exe):
    env = {k: v for k, v in os.environ.items() if not k.startswith("M4_")}
    proc = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, encoding="utf-8", env=env)

    def request(data):
        proc.stdin.write(wire(data) + "\n")
        proc.stdin.flush()
        return parse(proc.stdout.readline())
    try:
        yield request
        proc.stdin.close()
        check(not proc.stdout.read() and proc.wait() == 0, "candidate exit")
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stdin.close()


def check_patch(ask, ops, digest, tx, snap):
    result = ask({"patch": semantic(ops, digest)})
    check(result.get("state") == snap["state"],
          f"tx{tx}: state {result.get('state')} != oracle {snap['state']}")
    diff = result["diff"]
    want = compact_diff(tx, snap["moved"], digest)
    actual = parse(diff)
    check(isinstance(actual, dict) and actual.keys() == want.keys() and
          all(wire(actual[key]) == wire(want[key]) for key in want),
          f"tx{tx}: scoped diff {diff[:500]} != oracle {wire(want)[:500]}")
    return diff


def rejection_checks(exe, case, book, digest, plan, snaps):
    failures = []
    for kind in ("budget", "t", "k"):
        try:
            with session(exe) as ask:
                check(ask(book) == {"state": snaps[0]["state"]}, "initial state")
                check(parse(ask({"describe": 1500})["digest"]) == digest, "non-repeatable digest")
                if kind == "budget":
                    budget_error(ask({"describe": 1, "detail": True}), 1)
                else:
                    for op in semantic([op for batch in plan for op in batch if op[0] == kind], digest):
                        batch = semantic(plan[0][:1], digest) + [op]
                        undeclared(ask({"patch": batch, "detail": True}), snaps[0]["state"])
                check_patch(ask, plan[0], digest, 2, snaps[1])
        except (AssertionError, ValueError) as exc:
            print(f"FAIL {case} {kind}: {exc}", flush=True)
            failures.append((case, kind))
    return failures


def compare(root, ids):
    exe = build("candidate")
    failures = []
    with (root / "actual").open("w") as counts:
        for case in ids:
            print(f"==> M4 candidate: {case}", flush=True)
            book, expect, plan, snaps = parse((root / case).read_text(encoding="utf-8"))
            with session(exe) as ask:
                check(ask(book) == {"state": snaps[0]["state"]}, f"{case}: initial state")
                text = ask({"describe": 1500})["digest"]
                digest = catalogue(text, expect)
                check(ask({"describe": 1}) == {"error": True}, f"{case}: tiny budget")
                check(ask({"describe": 1500}) == {"digest": text}, f"{case}: repeat digest")
                bad = semantic(plan[0][:1], digest) + [["t", len(digest["t"]), "unknown", 0, "91"]]
                check(ask({"patch": bad}) == {"error": True, "state": snaps[0]["state"]},
                      f"{case}: non-atomic rejection")
                scalar = semantic(plan[0][:1], digest)[0][2]
                for dr, dc in ((0, 1), (-1, 0)):
                    check(ask({"patch": [["n", scalar, dr, dc, "9"]]}) ==
                          {"error": True, "state": snaps[0]["state"]}, f"{case}: named range overrun")
                for tx, (ops, snap) in enumerate(zip(plan[:-2], snaps[1:-2], strict=True), 2):
                    diff = check_patch(ask, ops, digest, tx, snap)
                    if tx == 2:
                        print(wire([case, "digest", text]), file=counts)
                        print(wire([case, "triple", diff]), file=counts)
                        refreshed = ask({"describe": 1500})["digest"]
                        digest = catalogue(refreshed, expect)
                        print(wire([case, "refresh", refreshed]), file=counts)
            with session(exe) as ask:
                ask(book)
                check(ask({"describe": 1500}) == {"digest": text}, f"{case}: fresh-process digest")
            failures.extend(rejection_checks(exe, case, book, parse(text), plan, snaps))
            declared, replay = declared_replay(book, plan)
            with session(exe) as ask:
                check(ask(declared) == {"state": snaps[0]["state"]}, f"{case}: declared initial state")
                declared_text = ask({"describe": 1500})["digest"]
                declared_expect = {**expect, "n": declared["names"]}
                declared_digest = catalogue(declared_text, declared_expect)
                for tx, (ops, snap) in enumerate(zip(replay, snaps[1:], strict=True), 2):
                    diff = check_patch(ask, ops, declared_digest, tx, snap)
                    if tx == 2:
                        print(wire([case + "-declared", "digest", declared_text]), file=counts)
                        print(wire([case + "-declared", "triple", diff]), file=counts)
                        refresh = ask({"describe": 1500})["digest"]
                        declared_digest = catalogue(refresh, declared_expect)
                        print(wire([case + "-declared", "refresh", refresh]), file=counts)
    count_tokens(root / "actual")
    print(f"Original campaign: {len(failures)} authority/typed-error failures", flush=True)
    return 3 if failures else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-only", action="store_true")
    args = parser.parse_args()
    seed = int(os.environ.get("M4_SEED", secrets.randbits(62)))
    print(f"M4 seed: {seed} ({PROFILE})", flush=True)
    with TemporaryDirectory() as scratch:
        root = Path(scratch)
        ids = prepare(root, seed, os.environ.get("M4_DEEP") == "1")
        if not args.oracle_only:
            return compare(root, ids)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
