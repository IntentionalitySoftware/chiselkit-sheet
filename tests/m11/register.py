"""The M11 register's oracle phase (docs/contracts/m11.md §9): each listed golden case differs from
Excel in pristine IronCalc, and each unlisted one matches it. Run before any candidate code."""

import sys
import tomllib

from golden import FORMATS, STRUCTURE
from golden_run import pristine_formats, pristine_structure
from harness import HERE, Failures

FIELDS = {"id", "kind", "cases", "pristine", "excel", "reason", "source"}


def load(text):
    """Entries of a register text, or a list of problems."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return None, [f"not TOML: {error}"]
    problems, seen, cases = [], set(), set()
    known = {c["id"] for c in STRUCTURE} | {f"format-{i}" for i in range(1, len(FORMATS) + 1)}
    if set(data) != {"entry"}:
        problems.append(f"top-level keys {sorted(data)}")
    for entry in data.get("entry", []):
        if set(entry) != FIELDS:
            problems.append(f"{entry.get('id')}: keys {sorted(entry)}")
            continue
        if entry["id"] in seen:
            problems.append(f"duplicate id {entry['id']}")
        seen.add(entry["id"])
        if entry["kind"] not in ("structure", "display"):
            problems.append(f"{entry['id']}: kind {entry['kind']}")
        if not entry["cases"] or not all(isinstance(c, str) and c in known for c in entry["cases"]):
            problems.append(f"{entry['id']}: unknown or empty cases {entry['cases']}")
        if cases & set(entry["cases"]):
            problems.append(f"{entry['id']}: a case listed twice")
        cases |= set(entry["cases"])
        if any(not isinstance(entry[k], str) or not entry[k].strip() for k in FIELDS - {"cases"}):
            problems.append(f"{entry['id']}: empty field")
    return data.get("entry", []), problems


def listed(entries):
    return {case for e in entries for case in e["cases"]}


def measure():
    """{case id: pristine differs from Excel}."""
    out = {case["id"]: bool(pristine_structure(case)) for case in STRUCTURE}
    shown = pristine_formats()
    for i, (_, _, excel) in enumerate(FORMATS, 1):
        out[f"format-{i}"] = shown[i] != excel
    return out


def verdicts(entries, measured):
    problems = []
    cases = listed(entries)
    for case, differs in measured.items():
        if differs and case not in cases:
            problems.append(f"{case}: pristine differs from Excel but no register entry lists it")
        if not differs and case in cases:
            problems.append(f"{case}: listed in the register but pristine already gives Excel's result (stale)")
    return problems


def main():
    failures = Failures()
    entries, problems = load((HERE / "deviations.toml").read_text())
    failures.extend(problems)
    measured = measure()
    failures.extend(verdicts(entries or [], measured))
    # Controls: a register without one entry, and one listing a case pristine gets right, must both fail.
    if entries:
        failures.check("control: dropping an entry is caught", verdicts(entries[1:], measured))
        stale = [dict(entries[0], cases=entries[0]["cases"] + ["insert-rows-moves-references"])] + entries[1:]
        failures.check("control: a stale case is caught", verdicts(stale, measured))
    for bad in ('[[entry]]\nid = "x"\n', "[[entry]]\n" + "\n".join(f'{k} = "v"' for k in sorted(FIELDS - {"cases"}))
                + '\ncases = ["no-such-case"]\n', "x = 1\n"):
        failures.check(f"control: the loader refuses {bad[:30]!r}", load(bad)[1])
    print(f"M11 register: {len(entries or [])} entries, {len(listed(entries or []))} listed cases, "
          f"{sum(measured.values())} pristine differences")
    return failures.report("register")


if __name__ == "__main__":
    sys.exit(main())
