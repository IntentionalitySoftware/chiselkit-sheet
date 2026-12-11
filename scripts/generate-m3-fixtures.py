#!/usr/bin/env python3
"""Generate (or byte-check) the ten locked M3/M4 workbooks; standard library only."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from fixture_models.models import MODELS, Record


ROOT = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
FIRST, LAST = 4, 1003


class Workbook:
    def __init__(self, spec, last):
        self.last = last
        self.sheets = [[1, "Sheet1"], [2, "Drivers"], [3, spec.sheet], [4, spec.matrix]]
        self.names = []
        self.cells = {}
        self.targets = set()

    def row(self, sheet, row, *inputs):
        for c, raw in enumerate(inputs, 1):
            addr = (sheet, row, c)
            if addr in self.cells or raw == "" or raw is None:
                raise ValueError(f"invalid or duplicate input {addr}")
            self.cells[addr] = str(raw)

    def summary(self, r, label, formula):
        self.row(1, r, label, "=" + formula)

    def as_dict(self):
        for t in self.targets:
            if not self.cells[t].startswith("="):
                raise ValueError(f"invalid formula target {t}")
        if len(self.cells) < 10000:
            raise ValueError("fixture under 10k populated cells")
        return {"sheets": self.sheets, "names": self.names,
                "cells": [(*addr, raw) for addr, raw in sorted(self.cells.items())],
                "targets": sorted(self.targets)}


    def total(self, sheet, col):
        return f"SUM({sheet}!{col}{FIRST}:{col}{self.last})"


def specialized_statements(book):
    total = book.total
    book.sheets.extend([[5, "CashFlow"], [6, "BalanceSheet"]])
    book.row(5, 1, "Consolidated cash flow, current year (USD)")
    for r, (label, col) in enumerate((
        ("Net income", "H"), ("Add back depreciation", "D"), ("Increase in receivables", "J"),
        ("Cash from operations", "K"), ("Cash used for investing", "L"),
    ), 3):
        book.row(5, r, label, "=" + total("Affiliates", col))
    book.row(5, 8, "Change in unrestricted cash", "=B6+B7")
    book.row(5, 9, "Cash reconciliation check", "=B3+B4-B5+B7-B8")
    book.row(6, 1, "Consolidated balance sheet (USD)")
    book.row(6, 3, "Account", "Opening", "Closing")
    book.row(6, 4, "Cash", "=OpeningCash", "=B4+CashFlow!B8")
    book.row(6, 5, "Receivables", "1600000000", "=B5+CashFlow!B5")
    book.row(6, 6, "Net PPE", "4200000000", "=B6+" + total("Affiliates", "N"))
    book.row(6, 7, "Total assets", "=B4+B5+B6", "=C4+C5+C6")
    book.row(6, 9, "Debt", "=OpeningDebt", "=B9")
    book.row(6, 10, "Equity", "=B7-B9", "=B10+CashFlow!B3")
    book.row(6, 11, "Liabilities plus equity", "=B9+B10", "=C9+C10")
    book.row(6, 12, "Balance check", "=B7-B11", "=C7-C11")
    book.targets.update([(5, 8, 2), (6, 12, 3)])


def fixture(spec, last=LAST, seed=None):
    b = Workbook(spec, last)
    total = b.total
    b.row(1, 1, spec.title)
    b.summary(3, spec.exposure_label, total(spec.sheet, "B"))
    b.summary(4, spec.total_label, total(spec.sheet, spec.total_col))
    b.summary(5, "Selected scenario for first exposure",
              f"OFFSET({spec.matrix}!$B$4,0,CaseIndex)")
    b.summary(6, "Linked desk quote", "INDIRECT(DeskQuote)")
    b.row(2, 1, "Workbook assumptions")
    b.row(2, 3, "Workbook name", "Current setting")
    for r, (name, value) in enumerate((*spec.assumptions, ("CaseIndex", 5),
                                       ("DeskQuote", f"{spec.matrix}!J8")), FIRST):
        b.names.append([name, f"Drivers!$B${r}"])
        b.row(2, r, name, value)
    b.row(3, 1, spec.title)
    b.row(3, 3, *spec.columns)
    if len(spec.columns) < 10 or len(spec.ticks) != 12:
        raise ValueError(f"invalid model definition {spec.slug}")
    record_key = spec.slug if seed is None else f"{spec.slug}:{seed}"
    for r in range(FIRST, last + 1):
        data = spec.records(Record(record_key, r))
        if len(data) != len(spec.columns):
            raise ValueError(f"header/data mismatch {spec.slug}")
        b.row(3, r, *(v.format(r=r) if isinstance(v, str) else v for v in data))
    b.row(4, 1, f"{spec.title} - sensitivity panel")
    b.row(4, 3, spec.axis, *spec.ticks)
    for r in range(FIRST, FIRST + 16):
        b.row(4, r, b.cells[3, r, 1], *(
            spec.scenario.format(c=chr(ord("B") + i), r=r) for i in range(len(spec.ticks))
        ))
    if spec.slug == "cap-table-waterfall":
        b.summary(11, "Distributable equity after fees and senior debt",
                  "MAX(0,ExitValue-DealFees-SeniorDebt)")
        b.summary(12, "Preference recovery fraction", "MIN(1,B11/B4)")
        b.summary(13, "Cash available to all participating shares", "MAX(0,B11-B4)")
        b.summary(14, "Holder gross payout control", total("Lots", "J") + "-B11")
        b.targets.update([(1, 13, 2), (3, 27, 12)])
    elif spec.slug == "three-statement":
        specialized_statements(b)
    elif spec.slug == "loan-amortization":
        b.summary(7, "Portfolio credit reserve after scheduled and extra principal",
                  total("Notes", "L"))
        b.targets.update([(1, 7, 2), (3, 47, 12)])
    elif spec.slug == "payroll-register":
        b.summary(7, "Take-home pay after retirement and withholding", total("PayRuns", "I"))
        b.targets.add((1, 7, 2))

    b.targets.update([(1, r, 2) for r in range(3, 7)])
    b.targets.update((4, r, c) for r, c in ((4, 2), (9, 7), (19, 13)))
    for r in (4, 5, 24, 119, 506, 908, last - 1, last):
        b.targets.update(((3, r, 6), (3, r, ord(spec.total_col) - ord("A") + 1)))
    return b.as_dict()


def encode(book):
    def compact(row):
        return json.dumps(row, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    fields = [f'  "{key}":[\n    ' + ",\n    ".join(map(compact, rows)) + "\n  ]"
              for key, rows in book.items()]
    return ("{\n" + ",\n".join(fields) + "\n}\n").encode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify without writing files")
    args = parser.parse_args()
    if not args.check:
        ROOT.mkdir(parents=True, exist_ok=True)
    expected_files = {m.slug + ".json" for m in MODELS}
    extra = {p.name for p in ROOT.glob("*.json")} - expected_files
    if extra:
        sys.exit("unexpected fixture(s): " + ", ".join(sorted(extra)))

    def compare_or_write(path, data):
        if not args.check:
            path.write_bytes(data)
        elif not path.is_file() or path.read_bytes() != data:
            sys.exit(f"fixture lock mismatch: {path.name}")

    manifest = []
    for spec in sorted(MODELS, key=lambda m: m.slug):
        book = fixture(spec)
        data = encode(book)
        path = ROOT / f"{spec.slug}.json"
        compare_or_write(path, data)
        manifest.append(f"{hashlib.sha256(data).hexdigest()}  {path.name}\n")
        print(f"{spec.slug}: {len(book['cells'])} cells, {len(book['targets'])} targets")
    compare_or_write(ROOT / "SHA256SUMS", "".join(manifest).encode("ascii"))


if __name__ == "__main__":
    main()
