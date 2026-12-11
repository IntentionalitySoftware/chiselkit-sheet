import random
import re
import zipfile
from xml.etree import ElementTree as ET

from build import HERE, ROOT, cmd


def check_xlsx(module, scratch, seed):
    base = ROOT / "oracle/ironcalc-upstream/xlsx/tests/basic_text.xlsx"
    path = "xl/worksheets/sheet1.xml"
    rng = random.Random(seed)
    for _ in range(2):
        a, b = rng.randrange(1, 10000), rng.randrange(20, 140)
        quote = scratch / "quote.xlsx"
        result = scratch / "recalculated.xlsx"
        with zipfile.ZipFile(base) as src, zipfile.ZipFile(quote, "w", zipfile.ZIP_DEFLATED) as dst:
            for name in src.namelist():
                data = src.read(name)
                if name == path:
                    row = (f'<sheetData><row r="1"><c r="A1"><v>{a}</v></c>'
                           f'<c r="B1"><v>{b}</v></c><c r="C1"><f>A1*B1</f><v>-1</v></c>'
                           '</row></sheetData>').encode()
                    data, count = re.subn(b"<sheetData>.*?</sheetData>", row, data, flags=re.S)
                    assert count == 1
                dst.writestr(name, data)
        cmd("node", HERE / "roundtrip.mjs", module, quote, result)
        with zipfile.ZipFile(result) as z:
            xml = ET.fromstring(z.read(path))
            cells = {c.attrib["r"]: c for c in xml.findall(".//{*}sheetData/{*}row/{*}c")}
            assert cells["C1"].findtext("{*}f") == "A1*B1", "export lost the live formula"
            for coord, n in (("A1", a), ("B1", b), ("C1", a * b)):
                assert float(cells[coord].findtext("{*}v")) == n, f"bad XLSX value at {coord}"
    print("tier3_xlsx: two stale-cache input archives imported, recalculated and exported")
