"""Small load-only and post-update controls for the M5 host inputs.

B4 is a loop only through an untaken arm, so it computes 7 (M9 §7, CHIS-85 F2);
B5 runs its loop and is #CIRC!."""

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m5/cycles"))
from rules import draw, num


HOST = {"audit": True, "load": {"clock_ms": 1704067200000, "seed": 73},
        "edit": {"clock_ms": 1740787200000, "seed": 227}}
RESTART = {"audit": True, "load": {"clock_ms": 1751328000000, "seed": 4},
           "edit": {"clock_ms": 1767225600000, "seed": 11}}
OUTPUTS = {"as_of": ["k", 1, "As of"], "sample": ["k", 1, "Sample"],
           "exposure": ["k", 1, "Exposure"], "loop": ["k", 1, "Loop"], "circular": ["k", 1, "Circular"]}
BOOK = {"sheets": [[1, "Sheet1"]], "names": [["Lots", "Sheet1!$D$8:$E$9"]],
        "cells": [[1, 1, 1, "As of"], [1, 1, 2, "=NOW()"],
                  [1, 2, 1, "Sample"], [1, 2, 2, "=RAND()"],
                  [1, 3, 1, "Exposure"], [1, 3, 2, "=SUM(Lots)"],
                  [1, 4, 1, "Loop"], [1, 4, 2, "=IF(FALSE,B4,7)"],
                  [1, 5, 1, "Circular"], [1, 5, 2, "=IF(TRUE,B5,7)"],
                  [1, 8, 4, "1"], [1, 8, 5, "2"], [1, 9, 4, "3"], [1, 9, 5, "4"]]}


def spec(n=3):
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    update = {"name": "book_lots", "description": "Book the final lot",
              "inputSchema": {**schema, "properties": {"units": {"type": "integer"}},
                              "required": ["units"]},
              "writes": {"units": ["n", "Lots", 1, 1]}, "outputs": OUTPUTS}
    return {"tools": [update, *({"name": f"review_lots_{i}", "description": "Review the position",
                                "inputSchema": schema, "writes": {}, "outputs": OUTPUTS}
                               for i in range(n - 1))]}


def values(host, tx, exposure):
    seconds = host["clock_ms"] // 1000
    return {"as_of": num(25569 + seconds // 86400 + seconds % 86400 / 86400),
            "sample": num(draw(host["seed"], tx, (1, 2, 2), 1)), "exposure": num(exposure),
            "loop": num(7), "circular": ["error", "#CIRC!"]}


def digest(host, tx, units):
    data = values(host, tx, 6 + units)
    commitment = hashlib.sha256()
    for s, r, c, raw in BOOK["cells"]:
        if (r, c) == (9, 5):
            raw = str(units)
        if c == 2:
            value = data[["as_of", "sample", "exposure", "loop", "circular"][r - 1]]
        else:
            value = num(float(raw)) if r >= 8 else ["text", raw]
        line = json.dumps([s, r, c, raw, value], separators=(",", ":"))
        commitment.update((line + "\n").encode())
    return commitment.hexdigest()
