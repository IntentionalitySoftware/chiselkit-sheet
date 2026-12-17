# Bryce check 2: small .xlsx files carrying each D2 formula, three ways.
#   excel        Excel's dynamic-array markup: cm="1", <f t="array" ref=spill>, _xlfn/_xlws prefixes,
#                xl/metadata.xml (XLDAPR), and cached values in every spilled cell (hand-built, not saved by Excel)
#   excelanchor  the same markup with only the anchor's cached value (spilled cells absent)
#   openpyxl     written by openpyxl: ws[cell] = "=FORMULA" (plain <f>, no prefix, no cached value)
import sys, os, zipfile
from openpyxl import Workbook
out = sys.argv[1]
MAXR = 1048576
HDR = ["id", "region", "amount"]
DATA = [[1, "East", 10], [2, "West", 20], [3, "East", 30], [4, "North", 40], [5, "East", 50]]
# name, anchor, plain formula, excel formula, result(rows of values; None = blank->0 filler), total spill rows
def tail(rows, total, width):
    return rows, total, width
CASES = [
  ("filter", "E1", 'FILTER(A:C,B:B="East")', '_xlfn._xlws.FILTER(A:C,B:B="East")', [r for r in DATA if r[1] == "East"], 3, 3),
  ("sort", "E1", "SORT(A:C)", "_xlfn._xlws.SORT(A:C)", DATA + [HDR], MAXR, 3),
  ("sortby", "E1", "SORTBY(A:A,C:C,-1)", "_xlfn.SORTBY(A:A,C:C,-1)", [["id"]] + [[r[0]] for r in sorted(DATA, key=lambda r: -r[2])], MAXR, 1),
  ("unique", "E1", "UNIQUE(B:B)", "_xlfn.UNIQUE(B:B)", [["region"], ["East"], ["West"], ["North"], [0]], 5, 1),
  ("filter-rows", "E1", 'FILTER(A2:C1048576,B2:B1048576="East")', '_xlfn._xlws.FILTER(A2:C1048576,B2:B1048576="East")', [r for r in DATA if r[1] == "East"], 3, 3),
  ("sort-rows", "E1", "SORT(A2:C1048576)", "_xlfn._xlws.SORT(A2:C1048576)", DATA, MAXR - 1, 3),
  ("acol", "C1", "A:A*2", "A:A*2", [[2 * i] for i in range(1, 5001)], MAXR, 1),
]
def col(c): return "ABCDEFGHIJ"[c]
def data_rows(name):
    if name == "acol": return [[i] for i in range(1, 5001)]
    return [HDR] + DATA
def strings_index(strs, s):
    if s not in strs: strs.append(s)
    return strs.index(s)
def cellxml(ref, v, strs):
    if isinstance(v, str): return f'<c r="{ref}" t="s"><v>{strings_index(strs, v)}</v></c>'
    return f'<c r="{ref}"><v>{v}</v></c>'
CT = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/><Override PartName="/xl/metadata.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheetMetadata+xml"/></Types>'''
RELS = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'''
WB = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets><calcPr calcId="191029"/></workbook>'''
WBRELS = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/><Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sheetMetadata" Target="metadata.xml"/></Relationships>'''
STYLES = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'''
META = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<metadata xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:xda="http://schemas.microsoft.com/office/spreadsheetml/2017/dynamicarray"><metadataTypes count="1"><metadataType name="XLDAPR" minSupportedVersion="120000" copy="1" pasteAll="1" pasteValues="1" merge="1" splitFirst="1" rowColShift="1" clearFormats="1" clearComments="1" assign="1" coerce="1" cellMeta="1"/></metadataTypes><futureMetadata name="XLDAPR" count="1"><bk><extLst><ext uri="{bdbb8cdc-fa1e-496e-a857-3c3f30c029c3}"><xda:dynamicArrayProperties fDynamic="1" fCollapsed="0"/></ext></extLst></bk></futureMetadata><cellMetadata count="1"><bk><rc t="1" v="0"/></bk></cellMetadata></metadata>'''
def excel(name, anchor, xf, result, total, width, full):
    acol = ord(anchor[0]) - 65
    strs = []
    rows = {}
    for i, r in enumerate(data_rows(name)):
        rows.setdefault(i + 1, []).extend(cellxml(f"{col(j)}{i+1}", v, strs) for j, v in enumerate(r))
    spill = f"{anchor}:{col(acol + width - 1)}{total}"
    # anchor
    v0 = result[0][0]
    vx = f't="str"' if isinstance(v0, str) else ""
    av = f"<v>{v0}</v>"
    first = f'<c r="{anchor}" cm="1"{(" " + vx) if vx else ""}><f t="array" ref="{spill}">{xf.replace("&", "&amp;").replace("<", "&lt;").replace(chr(34), "&quot;")}</f>{av}</c>'
    cells1 = [first]
    if full:
        cells1 += [cellxml(f"{col(acol+j)}1", result[0][j], strs) for j in range(1, width)]
    rows[1] = rows.get(1, []) + cells1
    if full:
        for i in range(1, total):
            r = result[i] if i < len(result) else [0] * width
            rows.setdefault(i + 1, []).extend(cellxml(f"{col(acol+j)}{i+1}", r[j], strs) for j in range(width))
    parts = []
    for rn in sorted(rows):
        parts.append(f'<row r="{rn}">' + "".join(sorted(rows[rn], key=lambda c: (len(c.split('"')[1]), c.split('"')[1]))) + "</row>")
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
             + "<sheetData>" + "".join(parts) + "</sheetData></worksheet>")
    sst = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="%d" uniqueCount="%d">' % (len(strs), len(strs))
           + "".join(f"<si><t>{s}</t></si>" for s in strs) + "</sst>")
    path = os.path.join(out, f"{name}.{'excel' if full else 'excelanchor'}.xlsx")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for n, t in [("[Content_Types].xml", CT), ("_rels/.rels", RELS), ("xl/workbook.xml", WB), ("xl/_rels/workbook.xml.rels", WBRELS),
                     ("xl/styles.xml", STYLES), ("xl/sharedStrings.xml", sst), ("xl/metadata.xml", META), ("xl/worksheets/sheet1.xml", sheet)]:
            z.writestr(n, t)
    return path, len(sheet)
def openpyxl_file(name, anchor, pf):
    wb = Workbook(); ws = wb.active
    for r in data_rows(name): ws.append(r)
    ws[anchor] = "=" + pf
    path = os.path.join(out, f"{name}.openpyxl.xlsx"); wb.save(path); return path
for name, anchor, pf, xf, result, total, width in CASES:
    for full in (True, False):
        p, n = excel(name, anchor, xf, result, total, width, full)
        print(os.path.basename(p), os.path.getsize(p), "sheetXmlBytes", n)
    p = openpyxl_file(name, anchor, pf)
    print(os.path.basename(p), os.path.getsize(p))
