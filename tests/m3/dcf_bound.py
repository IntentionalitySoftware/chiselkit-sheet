"""Materialize named references in DCF's formulas for a paired M2/M3 edit timing."""

import json
from pathlib import Path
import re
import sys


f = json.loads((Path(__file__).resolve().parents[1] / "fixtures/dcf.json").read_bytes())
names = dict(f["names"])
pattern = re.compile(r"\b(" + "|".join(map(re.escape, names)) + r")\b")
for cell in f["cells"]:
    if cell[3].startswith("="):
        cell[3] = pattern.sub(lambda m: names[m[0]], cell[3])
f["names"] = []
json.dump(f, sys.stdout)
