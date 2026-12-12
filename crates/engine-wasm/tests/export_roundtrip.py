"""Run after scripts/verify.sh --m8-only, using its public hosts and independent OOXML reader."""

import os
import random
import re
import sys
import tempfile
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/m8"))
import cases
import export_check as gate
from hosts import Peer

XML_FORBIDDEN = re.compile("[\0-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
ESCAPE = re.compile(r"_x([0-9a-fA-F]{4})_")
M = gate.MAIN


def strings(seed):
    rng = random.Random(seed)
    tokens = [
        "_x0041_", "_x005F_", "_x005f_x0041_", "_x0041_x005F_", "_xD800_", "_xdfff_",
        "_xD83D__xDE80_", "_x0000_", "_xFFFF_", "_x000D_", "_x0041", "_x+123_",
        "_X000A_", "_x1🚀_", "_x", "x005F_", "_", "&<>\"'", "]]>", "&amp;", "&#xD;",
        "🚀𝄞", "\U0010ffff", "e\u0301", "试算", "=", "'", '"', '""', "  ", "\r\n\t  \r",
        "\t", "\x7f\u0085", "\u00a0", "_xlfn.LAMBDA", "_xlpm.y", "A1", "1e9", "TRUE",
    ]
    yield from ["", "SKU_x0041_", "=1+1", "'=1+1", "  =text  ", *tokens]
    for _ in range(240):
        yield "".join(rng.choices(tokens, k=rng.randint(1, 12))) + f"_x{rng.randrange(65536):04x}_"
    for code in [*range(32), 0xfffe, 0xffff]:
        yield "_x0041" + chr(code) + "_x005F_"
    yield ("🚀\t _x005F_x0041_<>&\"" * 2000)[:32767]


def literal(text):
    return '"' + text.replace('"', '""') + '"'


def recalc_literal(source):
    """The gate parses plain literals. Excel doubles a quote between their fragments."""
    assert source[0] == source[-1] == '"'
    return '"'.join(gate.evaluate(gate.parse(f'"{s}"'), {}) for s in source[1:-1].split('""'))


def cell_text(raw):
    return ESCAPE.sub(lambda m: chr(int(m[1], 16)), raw or "")


def independent(data, values, formulas):
    with ZipFile(BytesIO(data)) as archive:
        rels, names, cells = gate.read_book(archive, ["Sheet1"])
        assert not names and len(cells) == 3 * len(values)
        sst = gate.ET.fromstring(archive.read(gate.part(rels, "sharedStrings")))
        strings = [cell_text(si.findtext(M + "t")) for si in sst.findall(M + "si")]
        for i, (row, expected) in enumerate(zip(values, formulas, strict=True), 1):
            a, b, c = [cells["Sheet1", col + str(i)] for col in "ABC"]
            assert [v.get("t") for v in (a, b, c)] == ["s", "str", "b"]
            sources = [v.findtext(M + "f") for v in (a, b, c)]
            assert [None if s is None else "=" + s for s in sources] == expected, i
            text = strings[int(a.findtext(M + "v"))]
            formula = sources[1]
            result = (recalc_literal(formula) if formula.startswith('"')
                      else gate.evaluate(formula, {f"A{i}": text}))
            assert sources[2] == f"A{i}=B{i}"
            actual = [["text", text], ["text", result], ["boolean", text == result]]
            cases.exact(actual, row)
            assert cell_text(b.findtext(M + "v")) == result, i
            assert c.findtext(M + "v") == str(int(text == result)), i


def stale_caches(data):
    result = BytesIO()
    with ZipFile(BytesIO(data)) as src, ZipFile(result, "w") as dest:
        for path in src.namelist():
            part = src.read(path)
            if path == gate.FIRST:
                part, count = re.subn(rb"</f><v>[^<]*</v>", b"</f><v>0</v>", part)
                assert count > 0
            dest.writestr(path, part)
    return result.getvalue()


def exercise(peer, corpus):
    book = cases.start(peer, save="base")
    inputs, values, formulas = [], [], []
    for i, text in enumerate(corpus, 1):
        source = f"A{i}" if XML_FORBIDDEN.search(text) else literal(text)
        formulas.append([None, "=" + source, f"=A{i}=B{i}"])
        values.append([["text", text], ["text", text], ["boolean", True]])
        inputs.extend(cases.edits((f"A{i}", "'" + text), (f"B{i}", "=" + source),
                                  (f"C{i}", formulas[-1][2])))
    for offset in range(0, len(inputs), 480):
        peer.call("apply", handle=book, edits=inputs[offset:offset + 480], save="commit", **cases.FIRST)
    area = f"A1:C{len(values)}"
    for restart in (False, True):
        if restart:
            peer.restart()
            book = cases.opened(peer.call("restore", save="restore"), cases.base_for(b""))
        cases.read(peer, book, area, values, formulas)
        data = peer.call("export", handle=book)
        cases.close(peer, book)
        independent(data, values, formulas)
        for version in (data, stale_caches(data)):
            reopened = cases.start(peer, version)
            cases.read(peer, reopened, area, values, formulas)
            cases.close(peer, reopened)


def names_and_inline(peer):
    tab = "S! ' 🏬\t&<>\"_x0041_"
    wire_tab = tab.replace("_x0041_", "_x005F_x0041_")
    address = "'" + tab.replace("'", "''") + "'!$A$1"
    value = "=_x0041_ & \"'🚀"
    source = literal(value)
    key = "SKU_x005F_"
    fn = f"_xlfn.LAMBDA(_xlpm.x,_xlpm.x&{source})"
    names = {"Label": source, "SKU_x005F_x005F_": address, "AppendSKU": fn}
    definitions = "".join(f'<definedName name="{k}">{escape(v)}</definedName>'
                          for k, v in names.items())
    extra = ('<c r="B1" t="inlineStr"><is><r><t>_x005F_x0041_</t></r>'
             '<r><t>_xD83D__xDE80__xD800_</t></r></is></c>'
             f'<c r="C1" t="str"><f t="array" ref="C1">{escape(source)}</f><v>stale</v></c>')
    rule = ('<conditionalFormatting sqref="A1"><cfRule type="expression" priority="1" dxfId="0">'
            f'<formula>A1={escape(source)}</formula></cfRule></conditionalFormatting>')
    hint = 'SKU_x005F_x0041_ & "🚀"'
    link = f'<hyperlinks><hyperlink ref="C1" location="A1" tooltip={quoteattr(hint)}/></hyperlinks>'
    data = gate.rewrite(cases.FIXTURES / "precedence.xlsx", [
        (gate.BOOK, 'name="Sheet1"', f'name={quoteattr(wire_tab)}'),
        (gate.BOOK, "</definedNames>", definitions + "</definedNames>"),
        (gate.FIRST, "</row>", extra + "</row>"),
        (gate.FIRST, "</worksheet>", rule + link + "</worksheet>"),
        ("xl/styles.xml", '<dxfs count="0"/>', '<dxfs count="1"><dxf/></dxfs>'),
        ("xl/styles.xml", 'name="normal"', f'name={quoteattr(hint)}'),
        ("docProps/core.xml", ">IronCalc User</dc:creator>", f">{escape(value)}</dc:creator>"),
        ("xl/theme/theme1.xml", 'name="Office Theme"><a:themeElements>',
         f'name={quoteattr(value + " Theme")}><a:themeElements>'),
    ]).getvalue()
    catalog = {"sheets": [[1, tab]], "names": [
        cases.name("Label", source), cases.name(key, address),
        cases.name("AppendSKU", f"LAMBDA(x,x&{source})"),
    ]}
    book = cases.start(peer, data)
    edits = cases.edits(("A1", "'" + value), ("D1", "=Label"), ("E1", "=" + key),
                        ("F1", '=AppendSKU("")'), ("G1", "=" + address))
    peer.call("apply", handle=book, edits=edits, **cases.FIRST)
    formulas = [[None, None, "=" + source, *[e["input"] for e in edits[1:]]]]
    values = [[["text", value], ["text", "_x0041_🚀_xD800_"], *[["text", value]] * 5]]
    for _ in range(2):
        cases.inspect(peer, book, catalog)
        cases.read(peer, book, "A1:G1", values, formulas)
        data = peer.call("export", handle=book)
        cases.close(peer, book)
        with ZipFile(BytesIO(data)) as archive:
            path = gate.part(gate.relationships(archive, ""), "officeDocument")
            root = gate.ET.fromstring(archive.read(path))
            assert root.find(f"{M}sheets/{M}sheet").get("name") == wire_tab
            saved = {n.get("name"): n.text for n in root.findall(f"{M}definedNames/{M}definedName")}
            cases.exact(saved, names)
            assert recalc_literal(saved["Label"]) == value
            rels = gate.relationships(archive, path)
            sheet = gate.ET.fromstring(archive.read(gate.part(rels, "worksheet")))
            assert sheet.findtext(f".//{M}cfRule/{M}formula") == "A1=" + source
            assert sheet.find(f".//{M}hyperlink").get("tooltip") == hint
            styles = gate.ET.fromstring(archive.read(gate.part(rels, "styles")))
            assert styles.find(f".//{M}cellStyle").get("name") == hint
            theme = gate.ET.fromstring(archive.read(gate.part(rels, "theme")))
            assert theme.get("name") == value + " Theme"
            core = gate.ET.fromstring(archive.read("docProps/core.xml"))
            assert core.findtext("{http://purl.org/dc/elements/1.1/}creator") == value
        book = cases.start(peer, data)
    cases.close(peer, book)


def unrepresentable(peer):
    book = cases.start(peer)
    for invalid in ["\ud800", "\udfff"]:
        peer.call("apply", handle=book, edits=cases.edits(("A1", invalid)),
                  error="InvalidRequest", **cases.FIRST)
    for char in ["\0", "\x0b", "\x1f", "\ufffe", "\uffff"]:
        source = "=" + literal(char)
        peer.call("apply", handle=book, edits=cases.edits(("A1", source)), **cases.FIRST)
        peer.call("export", handle=book, error="ExportFailed")
        cases.read(peer, book, "A1", [[["text", char]]], [[source]])
    cases.close(peer, book)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("This property requires Python assertions")
    seed = int(os.environ.get("EXPORT_SEED", 8002))
    corpus = list(strings(seed))
    module = ROOT / "target/m5/wasm/tier3_xlsx.wasm"
    for kind in sys.argv[1:] or ("native", "node", "workerd"):
        with tempfile.TemporaryDirectory() as tmp, Peer(kind, Path(tmp) / kind, module) as peer:
            exercise(peer, corpus)
            names_and_inline(peer)
            unrepresentable(peer)
            print(f"{kind}: {len(corpus)} strings (seed {seed}), replay, names and XML bounds OK")
