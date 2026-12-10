#!/usr/bin/env python3
"""Aggregate twiggy top (csv) by crate / ironcalc_base module. usage: attrib.py <names.wasm>"""
import csv, io, re, subprocess, sys, collections
out = subprocess.run(["twiggy", "top", "-n", "1000000", "--format", "csv", sys.argv[1]], capture_output=True, text=True).stdout
agg = collections.Counter(); total = 0
for row in csv.DictReader(io.StringIO(out)):
    name = row["Name"]; size = int(row["ShallowSize"])
    if name.startswith("custom section '.debug") or name == '"function names" subsection' or name.startswith("Σ"): continue
    total += size
    n = re.sub(r"\[[0-9a-f]+\]", "", name)
    if n.startswith("data segment"): key = n
    else:
        m = re.search(r"(ironcalc_base::(?:functions::)?\w+)", n) or re.search(r"([a-z_][a-z0-9_]*)::", n)
        key = m.group(1) if m else ("<other: %s>" % n[:40])
        if "ironcalc_base" in n and not key.startswith("ironcalc_base"): key = "ironcalc_base (generic inst.)"
    agg[key] += size
print(f"total (code+data, no debug/names): {total}")
for k, v in agg.most_common(30): print(f"{v:>9} {100*v/total:5.1f}%  {k}")
