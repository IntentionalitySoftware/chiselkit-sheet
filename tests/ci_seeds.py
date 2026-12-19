"""Deterministic blocking gate (Noggin 2026-12-14, docs/ci.md).

    python3 -B tests/ci_seeds.py

Every randomized gate step draws from a seed variable that scripts/seeds.sh commits, so a commit
gives the same result on every blocking run; fresh seeds run only in the non-blocking
.github/workflows/explore.yml. Checks:
* scripts/seeds.sh commits an integer for every seed variable a gate step reads (tests/,
  crates/diff-harness/, scripts/), except M3_SEED (it defaults to M2_SEED) and M8_SEED (fixed in
  tests/m8/roundtrip.rs);
* the blocking workflow sets none of them and never passes github.run_id;
* the exploration workflow sets every one of them to "random";
* every verify script sources scripts/seeds.sh and draws no seed of its own;
* sourcing scripts/seeds.sh twice gives the same seeds, and "random" draws and prints a new one.
Controls: a blocking seed from github.run_id, a verify script drawing its own seed, an exploration
workflow missing a variable and a seed set missing a variable that a step reads must each fail.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEEDS = ROOT / "scripts/seeds.sh"
BLOCKING = ROOT / ".github/workflows/verify.yml"
EXPLORE = ROOT / ".github/workflows/explore.yml"
VERIFY = ["scripts/verify.sh", "scripts/verify-m5.sh", "scripts/verify-m6.sh", "scripts/verify-m9.sh",
          "scripts/verify-m9b.sh", "scripts/verify-m10.sh", "scripts/verify-m11.sh",
          "scripts/verify-m12.sh", "scripts/verify-m13.sh"]
FIXED_ELSEWHERE = {"M3_SEED", "M8_SEED"}
READ = re.compile(r'(?:environ\.get\(|getenv\(|env::var\(|environ\[)"([A-Z0-9_]*SEED)"|process\.env\.([A-Z0-9_]*SEED)')
DRAW = re.compile(r"secrets\.randbits|SystemRandom|secrets\.randbelow")


def committed(text):
    return dict(re.findall(r"^committed_seed (\w+) (\d+) \d+$", text, re.M))


def read_seeds():
    found = set()
    for base in ("tests", "crates/diff-harness", "scripts"):
        for path in (ROOT / base).rglob("*"):
            if path.suffix in (".py", ".rs", ".sh", ".mjs") and "target" not in path.parts and path.is_file():
                found |= {a or b for a, b in READ.findall(path.read_text(errors="replace"))}
    return found


def problems(seeds_text, blocking, explore, scripts, reads):
    out = []
    seeds = committed(seeds_text)
    missing = reads - set(seeds) - FIXED_ELSEWHERE
    if missing:
        out.append(f"seed variables read by a gate step but not committed in scripts/seeds.sh: {sorted(missing)}")
    if "run_id" in blocking:
        out.append("the blocking workflow passes github.run_id")
    for name in seeds:
        if re.search(rf"^\s*{name}\s*:", blocking, re.M):
            out.append(f"the blocking workflow sets {name}")
        if not re.search(rf"^\s*{name}:\s*random\s*$", explore, re.M):
            out.append(f"the exploration workflow does not set {name} to random")
    for path, text in scripts.items():
        if "source scripts/seeds.sh" not in text:
            out.append(f"{path} does not source scripts/seeds.sh")
        if DRAW.search(text):
            out.append(f"{path} draws its own seed")
    return out


def sourced(env):
    script = "source scripts/seeds.sh; for n in " + " ".join(committed(SEEDS.read_text())) + '; do echo "$n=${!n}"; done'
    run = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return run.stdout, run.stderr


def main():
    seeds_text, blocking, explore = SEEDS.read_text(), BLOCKING.read_text(), EXPLORE.read_text()
    scripts = {p: (ROOT / p).read_text() for p in VERIFY}
    reads = read_seeds()
    found = problems(seeds_text, blocking, explore, scripts, reads)
    base = {k: v for k, v in os.environ.items() if not k.endswith("SEED")}
    first, second = sourced(base)[0], sourced(base)[0]
    if first != second or any(not line.split("=", 1)[1].isdigit() for line in first.split()):
        found.append(f"scripts/seeds.sh is not deterministic: {first!r} then {second!r}")
    drawn, printed = sourced({**base, "M9_SEED": "random"})
    if "M9_SEED=random" in drawn or "exploration seed M9_SEED=" not in printed or drawn == first:
        found.append(f"M9_SEED=random does not draw and print a fresh seed: {drawn!r} {printed!r}")
    controls = {
        "a blocking seed from github.run_id": problems(
            seeds_text, blocking.replace("    steps:", "    env:\n      M9_SEED: ${{ github.run_id }}\n    steps:", 1),
            explore, scripts, reads),
        "a verify script drawing its own seed": problems(
            seeds_text, blocking, explore,
            {**scripts, VERIFY[3]: scripts[VERIFY[3]] + "export M9_SEED=$(python3 -c 'import secrets; print(secrets.randbits(62))')\n"},
            reads),
        "an exploration workflow missing M10_SEED": problems(
            seeds_text, blocking, explore.replace("  M10_SEED: random\n", ""), scripts, reads),
        "a seed set missing PROPTEST_RNG_SEED": problems(
            re.sub(r"^committed_seed PROPTEST_RNG_SEED .*\n", "", seeds_text, flags=re.M), blocking,
            explore.replace("  PROPTEST_RNG_SEED: random\n", ""), scripts, reads),
    }
    for name, got in controls.items():
        if not got:
            found.append(f"control passes: {name}")
    for problem in found:
        print(f"CI SEEDS FAIL {problem}")
    if found:
        return 1
    print(f"CI seeds OK ({len(committed(seeds_text))} committed seeds cover {len(reads)} seed variables read by gate "
          f"steps; blocking workflow fixed, exploration random; {len(controls)} controls refused)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
