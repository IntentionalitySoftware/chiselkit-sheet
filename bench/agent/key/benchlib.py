"""Shared helpers for the benchmark's key side: paths, LibreOffice recalculation, grid loading, formula normalisation."""
import datetime
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

BENCH = Path(os.environ.get("CHISELKIT_BENCH", Path.home() / "chiselkit-bench"))
SOFFICE = BENCH / "tools/LibreOffice.app/Contents/MacOS/soffice"
VENV_PY = BENCH / "venv/bin/python"
KIT = BENCH / "kit"
KEY = Path(__file__).resolve().parent
RUNS = BENCH / "runs"

ERRORS = {"#REF!", "#VALUE!", "#DIV/0!", "#NAME?", "#N/A", "#NUM!", "#NULL!", "#SPILL!", "#CALC!", "#CIRC!", "#ERROR!"}


def is_error(v):
    return isinstance(v, str) and v in ERRORS


def lo_convert(src, outdir, timeout=300, profile=None):
    """Open src in headless LibreOffice and save it as xlsx in outdir; LibreOffice recalculates cells that have no cached value."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="lo-profile-") as tmp_profile:
        cmd = [str(SOFFICE), "--headless", "--norestore", "-env:UserInstallation=file://" + str(profile or tmp_profile),
               "--convert-to", "xlsx:Calc MS Excel 2007 XML", "--outdir", str(outdir), str(src)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = outdir / (Path(src).stem + ".xlsx")
    if r.returncode != 0 or not out.exists():
        raise RuntimeError("soffice failed: " + r.stderr[-500:])
    return out


def scrub(src, dst):
    """Drop every cached value (openpyxl saves formulas only) so a following LibreOffice load must calculate."""
    import openpyxl
    wb = openpyxl.load_workbook(src)
    wb.save(dst)
    return dst


def recalc(src, workdir):
    """An independent recalculation of src: scrub cached values, let LibreOffice calculate, return the new xlsx path."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    scrubbed = workdir / "scrubbed.xlsx"
    scrub(src, scrubbed)
    out = lo_convert(scrubbed, workdir / "recalc")
    return out


def load_values(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    return {ws.title: {c.coordinate: c.value for row in ws.iter_rows() for c in row if c.value is not None} for ws in wb}


def load_formulas(path):
    """{sheet: {coord: value-or-formula}} with formulas as strings starting with '='."""
    import openpyxl
    wb = openpyxl.load_workbook(path)
    out = {}
    for ws in wb:
        cells = {}
        for row in ws.iter_rows():
            for c in row:
                if c.value is not None:
                    cells[c.coordinate] = c.value
        out[ws.title] = cells
    return out


def is_formula(v):
    return isinstance(v, str) and v.startswith("=") and len(v) > 1


def norm_formula(f):
    """Case and space insensitive form of a formula, leaving text literals alone."""
    f = f.lstrip("=")
    out, quote = [], False
    for ch in f:
        if ch == '"':
            quote = not quote
        if quote or not ch.isspace():
            out.append(ch if quote else ch.upper())
    return "".join(out)


def canon_value(v):
    """JSON-safe, comparison-friendly cell value: dates become ISO text, whole floats stay numbers."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.date().isoformat() if isinstance(v, datetime.datetime) else v.isoformat()
    return v


def serial_to_iso(n):
    return (datetime.date(1899, 12, 30) + datetime.timedelta(days=int(n))).isoformat()


def close(a, b, rel=1e-6, abs_=1e-9):
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= max(abs_, rel * max(abs(a), abs(b)))
    return a == b


COORD = re.compile(r"^([A-Z]+)(\d+)$")


def split_coord(c):
    m = COORD.match(c)
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)), col


def coord(row, col):
    s = ""
    while col:
        col, r = divmod(col - 1, 26)
        s = chr(65 + r) + s
    return "%s%d" % (s, row)
