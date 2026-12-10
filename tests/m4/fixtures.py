"""Locked M3 models and seeded semantic-addressability challenges (no engine imports)."""

import json
import random
import re
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCKED = ROOT / "tests/fixtures"
LABELS = Path(__file__).with_name("labels")
sys.path.insert(0, str(ROOT / "scripts"))
from fixture_models.models import MODELS, Record


def letters(n):
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


A1 = r"(\$?)([A-Z]+)(\$?)([1-9][0-9]*)"
REFERENCE = re.compile(r"(?<![A-Za-z0-9_])(?:([A-Za-z][A-Za-z0-9]*)!)?" + A1
                       + r"(?::" + A1 + r")?(?![A-Za-z0-9_])")
DESKS = ("Alder", "Birch", "Copper", "Cobalt", "Maple", "Silver", "Cedar", "Ember",
         "Willow", "Flint", "Aspen", "Onyx", "Coral", "Sage", "Hazel", "Iris")
PLACES = ("Crossing", "Harbor", "Hill", "Meadow", "Point", "Field", "Grove", "Reach",
          "Bridge", "Pier", "Cove", "Ridge", "Lake", "Vale", "Bay", "Brook")
DRIVERS = {
    "TaxRate": "Levy", "WorkingCapitalRate": "Float", "GrowthRate": "Expansion",
    "HurdleRate": "RequiredYield", "TerminalGrowth": "PerpetuityStep",
    "AcquisitionCost": "Onboarding", "CohortAge": "ElapsedMonths", "GrossMargin": "RetainedShare",
    "FuelSurcharge": "EnergyUplift", "HandlingPerTonne": "LoadingCost", "MinimumCharge": "Floor",
    "ExitValue": "Consideration", "DealFees": "ClosingExpense", "SeniorDebt": "FirstLien",
    "SafetyDays": "BufferHorizon", "LeadDays": "TransitTime", "PeriodDays": "WindowLength",
    "StatutoryTax": "IncomeLevy", "OpeningCash": "StartingLiquidity", "OpeningDebt": "InitialBorrowing",
    "PlanFx": "BudgetConversion", "CloseFx": "SpotConversion", "ReviewThreshold": "AlertLimit",
    "ServicingSpread": "YieldIncrement", "PrepayRate": "ExtraPaydown", "ReserveRate": "LossAllowance",
    "OvertimeFactor": "PremiumMultiple", "RetirementRate": "SavingsShare", "EmployerTaxRate": "PayrollLevy",
    "ScrapRate": "MaterialLoss", "FreightPerUnit": "DeliveryCost", "CommissionRate": "BrokerShare",
}


class Layout:
    def __init__(self, sheets, rng):
        self.by_name = {name: s for s, name in sheets}
        self.ids = {s: s for s, _ in sheets}
        self.names = dict(sheets)
        self.shifts = {s: (0, 0) for s, _ in sheets}
        order = [s for s, _ in sheets[1:]]
        if rng:
            self.ids.update(zip(order, rng.sample(range(11, 98), len(order))))
            aliases = [first + last for first in DESKS for last in PLACES]
            self.names.update(zip(order, rng.sample(aliases, len(order))))
            self.shifts = {s: (rng.randint(1, 19), rng.randint(1, 11)) for s, _ in sheets}
            rng.shuffle(order)
            if order == [s for s, _ in sheets[1:]]:
                order.reverse()
        self.sheets = [[self.ids[s], self.names[s]] for s in [1, *order]]

    def address(self, s, r, c):
        dr, dc = self.shifts[s]
        return [self.ids[s], r + dr, c + dc]

    def translate(self, raw, home, last):
        """Translate authored ledger expressions, including sheet-inherited range endpoints."""
        def replace(m):
            sheet, *coords = m.groups()
            s = self.by_name[sheet] if sheet else home

            def cell(c_abs, col, r_abs, row):
                c = 0
                for ch in col:
                    c = 26*c + ord(ch) - 64
                _, r, c = self.address(s, int(row), c)
                return f"{c_abs}{letters(c)}{r_abs}{r}"

            lhs = (self.names[s] + "!" if sheet else "") + cell(*coords[:4])
            if coords[4] is None:
                return lhs
            if s == 3 and coords[7] == "1003":
                coords[7] = str(last)
            return lhs + ":" + cell(*coords[4:])
        return REFERENCE.sub(replace, raw)


def _factor(value, pct):
    return format(Decimal(value) * pct / 100, "f")


def _author(spec, locked, rng):
    layout = Layout(locked["sheets"], rng)
    n, height, width = 1000, 16, len(spec.ticks)
    names = {k: k for k, _ in locked["names"]}
    if rng:
        n = rng.randint(930, 1188)
        n += n >= 1000
        height, width = rng.randint(12, 26), rng.randint(9, 12)
        names.update((k, rng.choice(DESKS) + DRIVERS[k]) for k, _ in spec.assumptions)
    last = 3 + n
    inputs = {tuple(c[:3]): c[3] for c in locked["cells"]}
    if rng:
        inputs = {a: v for a, v in inputs.items() if not (a[0] in (3, 4) and a[1] >= 4)}
        salt = f"{spec.slug}:{rng.getrandbits(64)}"
        for s, _ in locked["sheets"]:
            region = rng.choice(DESKS) + " " + rng.choice(PLACES)
            inputs[s, 1, 1] = region + rng.choice((" quarterly review", " annual report", " planning memo"))
        for r, choices in (
                (3, ("Exposure baseline", "Source total", "Aggregate basis")),
                (4, ("Headline measure", "Reported outcome", "Result at close")),
                (5, ("Selected stress result", "Current trial mark", "Active case outcome")),
                (6, ("External mark", "Observed quote", "Linked indication"))):
            inputs[1, r, 1] = f"{rng.choice(choices)} ({rng.choice(DESKS)})"
        for s, c, choices in (
                (2, 1, ("Key", "Control", "Parameter")), (2, 2, ("Setting", "Basis", "Reading")),
                (3, 1, ("Record key", "Entity", "Source ID")), (3, 2, ("Basis", "Exposure", "Base amount")),
                (3, ord(spec.total_col) - 64, ("Reported amount", "Outcome", "Contribution to total")),
                (4, 1, ("Trial basis", "Stress input", "Scenario level"))):
            inputs[s, 3, c] = f"{rng.choice(choices)} ({rng.choice(DESKS)})"
        for r in range(4, last + 1):
            for c, v in enumerate(spec.records(Record(salt, r)), 1):
                inputs[3, r, c] = str(v).format(r=r)
        scenario_scale = Decimal(rng.randint(950001, 999999)) / 1_000_000
        for r in range(4, 4 + height):
            inputs[4, r, 1] = inputs[3, r, 1]
            for c in range(2, 2 + width):
                outcome = spec.scenario.format(c=letters(c), r=r)
                inputs[4, r, c] = f"=({outcome[1:]})*{scenario_scale}"
        for c in range(2 + width, 2 + len(spec.ticks)):
            del inputs[4, 3, c]
        for i in range(2, 2 + width):
            t = inputs[4, 3, i]
            inputs[4, 3, i] = str(int(t) + 1) if "." not in t else _factor(t, 102)

    settings = [(k, str(v)) for k, v in spec.assumptions]
    case_col, quote_r, quote_c = 5, 8, 10
    if rng:
        settings = [(k, str(int(v) + 1) if k == "CohortAge" else _factor(v, rng.randint(101, 109)))
                    for k, v in settings]
        case_col = rng.randrange(width)
        quote_r, quote_c = rng.randrange(4, 4 + height), rng.randrange(2, 2 + width)
    settings.extend([("CaseIndex", str(case_col)), ("DeskQuote", f"{spec.matrix}!{letters(quote_c)}{quote_r}")])
    if rng:
        rng.shuffle(settings)
    labels = {k: [] for k in ("inputs", "kpis", "tables", "templates", "triple")}
    defined = []
    driver = "OpeningDebt" if spec.slug == "three-statement" else spec.assumptions[0][0]
    stock_scenario = {"SafetyDays": "180", "LeadDays": "90", "PeriodDays": "7"}
    selected = stock_scenario.keys() if spec.slug == "inventory-ledger" else {driver, "CaseIndex", "DeskQuote"}
    for r, (key, value) in enumerate(settings, 4):
        addr = layout.address(2, r, 2)
        inputs[2, r, 1] = names[key]
        if key == "DeskQuote":
            value = layout.translate(value, 4, last)
        inputs[2, r, 2] = value
        defined.append([names[key], layout.translate(f"Drivers!$B${r}", 2, last)])
        labels["inputs"].append([names[key], *addr])
        if key in selected:
            if spec.slug == "inventory-ledger":
                patch = stock_scenario[key]
            elif key == "CaseIndex":
                patch = str((case_col + 1) % width)
            elif key == "DeskQuote":
                patch = layout.translate(f"{spec.matrix}!{letters(2 + (quote_c - 1) % width)}"
                                         f"{4 + (quote_r - 3) % height}", 4, last)
            else:
                patch = _factor(value, 107)
            labels["triple"].append([*addr, patch])
    if rng:
        defined.append(["ExposureBand", layout.translate(f"{spec.sheet}!$B$4:$B$1003", 3, last)])
        defined.append(["InputWindow", layout.translate(f"{spec.sheet}!$B$6:$C$7", 3, last)])
        inputs[1, 3, 2] = "=SUM(ExposureBand)"
        substitutions = re.compile(r"\b(" + "|".join(names) + r")\b")
        for (s, r, c), raw in inputs.items():
            if raw.startswith("="):
                raw = substitutions.sub(lambda m: names[m[0]], raw)
                inputs[s, r, c] = layout.translate(raw, s, last)

    for (s, r, c), v in sorted(inputs.items()):
        if s in (1, 5) and c == 2:
            labels["kpis"].append([inputs[s, r, 1], *layout.address(s, r, c)])
        if s == 6 and r > 3 and c > 1:
            label = f"{inputs[s, r, 1]} / {inputs[s, 3, c]}"
            key = "kpis" if v.startswith("=") else "inputs"
            labels[key].append([label, *layout.address(s, r, c)])

    def table(s, bottom, cols):
        labels["tables"].append([*layout.address(s, 3, 1), layout.address(s, bottom, 1)[1],
                                 [inputs[s, 3, c] for c in range(1, cols + 1)]])

    table(2, 3 + len(settings), 2)
    table(3, last, len(spec.columns))
    table(4, 3 + height, width + 1)
    if spec.slug == "three-statement":
        table(6, 12, 3)

    def template(s, r, c, end_r, end_c):
        labels["templates"].append([*layout.address(s, r, c), *layout.address(s, end_r, end_c)[1:],
                                    inputs[s, r, c]])

    c = 1
    while c <= len(spec.columns):
        end = 16 if spec.slug == "dcf" and c == 12 else c
        if inputs[3, 4, c].startswith("="):
            template(3, 4, c, last, end)
        c = end + 1
    template(4, 4, 2, 3 + height, 1 + width)
    if spec.slug == "three-statement":
        for r in (7, 11, 12):
            template(6, r, 2, r, 3)

    def target(s, r, c):
        if s == 3 and r in (1002, 1003):
            r += n - 1000
        if s == 4 and (r, c) == (19, 13):
            r, c = 3 + height, 1 + width
        return layout.address(s, r, c)

    book = {"sheets": layout.sheets, "names": defined,
            "cells": sorted([*layout.address(*a), raw] for a, raw in inputs.items()),
            "targets": sorted(target(*a) for a in locked["targets"])}
    return book, labels


def _read(spec):
    return json.loads((LOCKED / f"{spec.slug}.json").read_bytes())


def cases(seed, variants=1):
    """Yield each locked workbook, then independent deterministic variants in M3 wire format."""
    if variants < 0:
        raise ValueError("variants must be nonnegative")
    for spec in sorted(MODELS, key=lambda m: m.slug):
        locked = _read(spec)
        base, labels = _author(spec, locked, None)
        if base != locked or labels != json.loads((LABELS / f"{spec.slug}.json").read_bytes()):
            raise AssertionError(f"{spec.slug}: workbook or semantic label lock mismatch")
        yield spec.slug, base, labels
        for i in range(1, variants + 1):
            rng = random.Random(f"m4:{seed}:{spec.slug}:{i}")
            yield f"{spec.slug}-v{i}", *_author(spec, locked, rng)


if __name__ == "__main__":
    if sys.argv[1:] != ["--write-labels"]:
        sys.exit("usage: fixtures.py --write-labels")
    LABELS.mkdir(exist_ok=True)
    for spec in MODELS:
        book = _read(spec)
        base, labels = _author(spec, book, None)
        if base != book:
            raise AssertionError(f"{spec.slug}: regenerated locked book differs")
        lines = [f'  "{key}":[\n    ' + ",\n    ".join(
            json.dumps(r, separators=(",", ":")) for r in rows) + "\n  ]" for key, rows in labels.items()]
        (LABELS / f"{spec.slug}.json").write_text("{\n" + ",\n".join(lines) + "\n}\n")
