# local-only variant: spilled text cached as t="str" inline values instead of shared strings
import sys, zipfile, re
src, dst = sys.argv[1], sys.argv[2]
zin = zipfile.ZipFile(src)
sst = re.findall(r"<si><t>(.*?)</t></si>", zin.read("xl/sharedStrings.xml").decode())
sheet = zin.read("xl/worksheets/sheet1.xml").decode()
def fix(m):
    ref, idx = m.group(1), int(m.group(2))
    return f'<c r="{ref}" t="str"><v>{sst[idx]}</v></c>' if ref[0] in "EFG" else m.group(0)
sheet = re.sub(r'<c r="([A-Z]+[0-9]+)" t="s"><v>([0-9]+)</v></c>', fix, sheet)
with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
    for n in zin.namelist(): z.writestr(n, sheet if n == "xl/worksheets/sheet1.xml" else zin.read(n))
