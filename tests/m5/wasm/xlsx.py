import random
import re
import zipfile
from xml.etree import ElementTree as ET

from build import HERE, ROOT, cmd


SHEET_XML = "xl/worksheets/sheet1.xml"


def write_sheet(file, sheet_data):
    base = ROOT / "oracle/ironcalc-upstream/xlsx/tests/basic_text.xlsx"
    with zipfile.ZipFile(base) as src, zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == SHEET_XML:
                data, count = re.subn(b"<sheetData>.*?</sheetData>", sheet_data.encode(), data, flags=re.S)
                assert count == 1
            dst.writestr(name, data)


def check_xlsx(module, scratch, seed):
    rng = random.Random(seed)
    for _ in range(2):
        a, b = rng.randrange(1, 10000), rng.randrange(20, 140)
        quote = scratch / "quote.xlsx"
        result = scratch / "recalculated.xlsx"
        write_sheet(quote, f'<sheetData><row r="1"><c r="A1"><v>{a}</v></c>'
                    f'<c r="B1"><v>{b}</v></c><c r="C1"><f>A1*B1</f><v>-1</v></c>'
                    '</row></sheetData>')
        cmd("node", HERE / "roundtrip.mjs", module, quote, result)
        with zipfile.ZipFile(result) as z:
            xml = ET.fromstring(z.read(SHEET_XML))
            cells = {c.attrib["r"]: c for c in xml.findall(".//{*}sheetData/{*}row/{*}c")}
            assert cells["C1"].findtext("{*}f") == "A1*B1", "export lost the live formula"
            for coord, n in (("A1", a), ("B1", b), ("C1", a * b)):
                assert float(cells[coord].findtext("{*}v")) == n, f"bad XLSX value at {coord}"
    print("tier3_xlsx: two stale-cache input archives imported, recalculated and exported")
