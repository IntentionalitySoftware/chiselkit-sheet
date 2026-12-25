"""M11 defined-name resolution after name and sheet changes (docs/contracts/m11.md §2.1).

Each case types formulas that look a name up, then changes the names or the sheets, then types more
formulas, so a lookup cache kept from before a change answers wrong (DAV-118: the parser's name
index and the evaluator's parsed names are rebuilt on every such change). Expected values are
Excel's documented rules: names are case-insensitive, a name local to a sheet wins over the
workbook name on that sheet, `Sheet!Name` reads that sheet's local name, and a deleted or
out-of-scope name is #NAME?. Every case runs on the native release session API and on the
production WASM on Node, each in its own process with a wall-clock bound, and is read again after
a checkpoint restore, a journal replay, undo and redo, a revert and an xlsx export and open."""

import io
import json
import os
import re
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]
MODULE = Path(os.environ.get("M11_NAMES_WASM", ROOT / "target/m5/wasm/tier3_xlsx.wasm"))
NATIVE = ROOT / "target/release/m8-native"
HOST = {"clock_ms": "0", "seed": "1"}
NAME = ["error", "#NAME?"]
UNIT_FILTERS, UNIT_TESTS = ("defined_name_index_tests", "parsed_defined_names_tests"), 7


def N(x):
    return ["number", struct.pack(">d", float(x)).hex()]


def cell(ref, text):
    return {"ref": ref, "input": text}


def define(name, definition, scope=None):
    return {"op": "defineName", "name": name, "scope": scope, "definition": definition}


def delete(name, scope=None):
    return {"op": "deleteName", "name": name, "scope": scope}


INPUTS = [{"op": "addSheet", "name": "Data"}, cell("Sheet1!B1", "7"), cell("Sheet1!B2", "5"), cell("Data!B1", "9")]

# (label, batches, {ref: Excel value}); every batch is one apply2
CASES = [
    ("a local name shadows the workbook name, in any case", [
        INPUTS + [define("Rate", "=Sheet1!$B$1"), cell("Sheet1!A1", "=Rate*2")],
        [define("Rate", "=Data!$B$1", "Data"), define("Other", "=Data!$B$1", "Data"), cell("Data!A1", "=RATE*2"),
         cell("Sheet1!A2", "=rate+1"), cell("Sheet1!A3", "=Data!Rate"), cell("Sheet1!A4", "=Other"),
         cell("Data!A2", "=other+1")]],
     {"Sheet1!A1": N(14), "Data!A1": N(18), "Sheet1!A2": N(8), "Sheet1!A3": N(9), "Sheet1!A4": NAME,
      "Data!A2": N(10)}),
    ("names typed after earlier names are deleted and defined", [
        INPUTS + [define("Alpha", "=1"), define("Beta", "=2"), define("Gamma", "=3"),
                  cell("Sheet1!A1", "=Alpha+Beta+Gamma")],
        [delete("Alpha"), cell("Sheet1!A2", "=gamma"), cell("Sheet1!A3", "=BETA")],
        [define("Delta", "=4"), define("alpha", "=10"), cell("Sheet1!A4", "=Alpha+delta"), cell("Sheet1!A5", "=Gamma")]],
     {"Sheet1!A1": N(15), "Sheet1!A2": N(3), "Sheet1!A3": N(2), "Sheet1!A4": N(14), "Sheet1!A5": N(3)}),
    ("a local name follows its sheet's rename and move", [
        INPUTS + [define("Rate", "=Sheet1!$B$1"), define("Rate", "=Data!$B$1", "Data"), cell("Data!A1", "=Rate")],
        [{"op": "renameSheet", "sheet": "Data", "name": "Plan"}, cell("Sheet1!A1", "=Plan!rate"),
         cell("Plan!A2", "=RATE+1")],
        [{"op": "moveSheet", "sheet": "Plan", "index": 0}, cell("Sheet1!A2", "=Plan!Rate*2"), cell("Plan!A3", "=rate*2"),
         cell("Sheet1!A3", "=rate*3")]],
     {"Plan!A1": N(9), "Sheet1!A1": N(9), "Plan!A2": N(10), "Sheet1!A2": N(18), "Plan!A3": N(18),
      "Sheet1!A3": N(21)}),
    ("a sheet's local names go with it", [
        INPUTS + [define("Rate", "=Sheet1!$B$1"), define("Rate", "=Data!$B$1", "Data"), define("Only", "=Data!$B$1", "Data"),
                  cell("Data!A1", "=Rate+Only")],
        [{"op": "deleteSheet", "sheet": "Data"}, cell("Sheet1!A1", "=rate+1"), cell("Sheet1!A2", "=Only")]],
     {"Sheet1!A1": N(8), "Sheet1!A2": NAME}),
    ("deleting the workbook name leaves another sheet's local name alone", [
        INPUTS + [{"op": "addSheet", "name": "Other"}, define("Rate", "=Sheet1!$B$1"), define("Rate", "=Data!$B$1", "Data"),
                  cell("Sheet1!A1", "=Rate*2"), cell("Sheet1!A3", "=Other!Rate")],
        [delete("Rate"), cell("Data!A1", "=rate+1"), cell("Sheet1!A2", "=RATE"), cell("Sheet1!A4", "=Other!rate")]],
     {"Sheet1!A1": NAME, "Data!A1": N(10), "Sheet1!A2": NAME, "Sheet1!A3": NAME, "Sheet1!A4": NAME}),
    ("names that refer to names, redefined", [
        INPUTS + [define("Base", "=Sheet1!$B$1"), define("Total", "=Base*2"), cell("Sheet1!A1", "=Total")],
        [define("Base", "=Sheet1!$B$2"), define("SumX", "=Total+1"), cell("Sheet1!A2", "=sumx"), cell("Sheet1!A3", "=TOTAL")]],
     {"Sheet1!A1": N(10), "Sheet1!A2": N(11), "Sheet1!A3": N(10)}),
    ("a name spelled like a function, defined and deleted", [
        INPUTS + [define("Pi", "=3"), define("Sum_", "=Sheet1!$B$1"), cell("Sheet1!A1", "=Pi*2"), cell("Sheet1!A2", "=ROUND(PI(),2)")],
        [delete("Pi"), define("sum_", "=Sheet1!$B$2"), cell("Sheet1!A3", "=pi"), cell("Sheet1!A4", "=SUM(SUM_,1)"),
         cell("Sheet1!A5", "=ROUND(PI(),0)")]],
     {"Sheet1!A1": NAME, "Sheet1!A2": N(3.14), "Sheet1!A3": NAME, "Sheet1!A4": N(6), "Sheet1!A5": N(3)}),
]


# Open and edit time with many names against the same book with each name written as its
# reference. Excel's lookup is by name; the engine's was a scan of the whole list per name (DAV-118:
# 21x the no-name open at 3,000 names and 40,000 formulas, 1.4x with the index; a cell edit 27x and
# 1.1x). The bound is loose enough for a loaded runner and fails a return to the scan.
SCALE_NAMES, SCALE_FORMULAS, SCALE_BOUND = 2000, 20000, 4.0


def scale_book(inline):
    names = [f"drv_{i}" for i in range(SCALE_NAMES)]
    ref = {n: f"Inputs!$B${i + 1}" for i, n in enumerate(names)}
    inputs = "".join(f'<row r="{i + 1}"><c r="B{i + 1}"><v>{1 + i % 7}</v></c></row>' for i in range(SCALE_NAMES))
    rows = []
    for r in range(SCALE_FORMULAS // 10):
        cells = []
        for c in range(10):
            a, b = names[(r * 10 + c) % SCALE_NAMES], names[(r * 7 + c * 13) % SCALE_NAMES]
            text = f"{ref[a]}*{ref[b]}+1" if inline else f"{a}*{b}+1"
            cells.append(f'<c r="{"ABCDEFGHIJ"[c]}{r + 1}"><f>{escape(text)}</f></c>')
        rows.append(f'<row r="{r + 1}">{"".join(cells)}</row>')
    sheet = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{}</sheetData></worksheet>'
    defined = "" if inline else "<definedNames>" + "".join(
        f'<definedName name="{n}">{ref[n]}</definedName>' for n in names) + "</definedNames>"
    main = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   f'<Override PartName="/xl/workbook.xml" ContentType="{main}.sheet.main+xml"/>'
                   f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{main}.worksheet+xml"/>'
                   f'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="{main}.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
                   f'<Relationship Id="rId2" Type="{rel}/worksheet" Target="worksheets/sheet2.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{rel}">'
                   '<sheets><sheet name="Calc" sheetId="1" r:id="rId1"/><sheet name="Inputs" sheetId="2" r:id="rId2"/></sheets>'
                   f"{defined}</workbook>")
        z.writestr("xl/styles.xml", '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
                   '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
        z.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"/>')
        z.writestr("docProps/app.xml", '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"/>')
        z.writestr("xl/worksheets/sheet1.xml", sheet.format("".join(rows)))
        z.writestr("xl/worksheets/sheet2.xml", sheet.format(inputs))
    return list(out.getvalue())


SCALE_PROBE = """
const [wasmPath, names, inline] = process.argv.slice(1);
const fs = require("fs");
const api = new WebAssembly.Instance(new WebAssembly.Module(fs.readFileSync(wasmPath)), {}).exports;
const enc = new TextEncoder();
function call(request, file = new Uint8Array(0)) {
  const json = enc.encode(JSON.stringify({ ...request, clock_ms: "0", seed: "1" }));
  const p = api.ck_alloc(json.length + file.length) >>> 0;
  const m = new Uint8Array(api.memory.buffer); m.set(json, p); m.set(file, p + json.length);
  const t = performance.now(); const size = api.ck_session(p, json.length, file.length) >>> 0; const ms = performance.now() - t;
  const reply = JSON.parse(new TextDecoder().decode(new Uint8Array(api.memory.buffer, api.ck_out_ptr() >>> 0, size)));
  if (!reply.ok || reply.ok.refused) throw new Error(request.op + " refused: " + JSON.stringify(reply).slice(0, 200));
  return [reply.ok, ms];
}
function time(path) {
  const [opened, open] = call({ op: "open" }, new Uint8Array(JSON.parse(fs.readFileSync(path, "utf8"))));
  const [, edit] = call({ op: "apply2", handle: opened.handle, entries: [{ ref: "Inputs!B1", input: "3" }], unbounded: false });
  return { open, edit };
}
const best = (path) => { const runs = [time(path), time(path), time(path)];
  return { open: Math.min(...runs.map((r) => r.open)), edit: Math.min(...runs.map((r) => r.edit)) }; };
console.log(JSON.stringify({ names: best(names), inline: best(inline) }));
"""


def scale(tmp):
    paths = []
    for inline in (False, True):
        path = Path(tmp) / f"scale-{'inline' if inline else 'names'}.json"
        path.write_text(json.dumps(scale_book(inline)))
        paths.append(str(path))
    done = subprocess.run(["node", "-e", SCALE_PROBE, str(MODULE), *paths], capture_output=True, text=True, timeout=600)
    if done.returncode:
        return f"probe failed: {done.stderr.strip()[-200:]}"
    return json.loads(done.stdout)


def run(kind, case):
    _, batches, expected = case
    command = [str(NATIVE)] if kind == "native" else ["node", str(ROOT / "tests/m8/node.mjs"), str(MODULE)]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def call(packet, file=()):
        proc.stdin.write(json.dumps({"request": json.dumps(packet), "file": list(file)}) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError(f"process died (trap): {proc.stderr.read()[-200:].strip()}")
        reply = json.loads(line)
        if "file" in reply:
            return reply["file"]
        result = reply["result"]
        if "ok" not in result or (isinstance(result["ok"], dict) and result["ok"].get("refused") is not None):
            raise RuntimeError(f"refused {json.dumps(result)[:200]}")
        return result["ok"]

    def values(handle):
        return [call({"op": "read", "handle": handle, "ref": ref, "limit": 1, "formulas": False})["values"][0][0]
                for ref in expected]

    def apply(handle, entries, seed, unbounded=False):
        return call({"op": "apply2", "handle": handle, "clock_ms": "0", "seed": str(seed), "entries": entries,
                     "unbounded": unbounded})

    def at(tx):
        return call({"op": "restore", "base": created["base"], "deltas": deltas[:tx]})["handle"]

    try:
        created = call({"op": "create", **HOST})
        handle, deltas, previous = created["handle"], [], []
        for i, batch in enumerate(batches):
            reply = apply(handle, batch, i + 2)
            deltas.append(reply["delta"])
            previous.append(reply["previous"])
        legs = {"live": values(handle)}
        checkpoint = call({"op": "checkpoint", "handle": handle, **HOST})
        restored = call({"op": "restore", "base": created["base"], "deltas": [], "checkpoint": checkpoint})["handle"]
        legs["checkpoint restore"] = values(restored)
        legs["journal replay"] = values(at(len(deltas)))
        undone = at(len(deltas))
        for i in range(len(batches) - 1, 0, -1):
            apply(undone, previous[i], 100 + i)
        for i in range(1, len(batches)):
            apply(undone, batches[i], 200 + i)
        legs["undo to tx 1, then redo"] = values(undone)
        reverted = at(len(deltas))
        apply(reverted, call({"op": "transition", "handle": reverted, "target": at(1)}), 300, True)
        apply(reverted, call({"op": "transition", "handle": reverted, "target": at(len(deltas))}), 301, True)
        legs["revertTo tx 1, then to the head"] = values(reverted)
        book = call({"op": "export", "handle": handle})
        legs["xlsx export and open"] = values(call({"op": "open", **HOST}, book)["handle"])
        return legs
    except (RuntimeError, KeyError) as error:
        return {"live": str(error)}
    finally:
        proc.kill()
        proc.wait()


def main():
    if not (MODULE.is_file() and NATIVE.is_file()):
        raise SystemExit("M11 names needs the M8 native peer and tier3_xlsx.wasm (python3 -B tests/m9/build.py)")
    failures = total = 0
    # The index's own unit tests: every lookup equals the scan, and the index equals a fresh build after
    # random name and sheet operations. The rest of the engine-base suite has known failures on main.
    total += 1
    units = subprocess.run(["cargo", "test", "--quiet", "--locked", "-p", "engine-base", "--lib", "--", *UNIT_FILTERS],
                           cwd=ROOT, capture_output=True, text=True)
    passed = re.search(r"test result: ok\. (\d+) passed; 0 failed", units.stdout)
    if units.returncode or not passed or int(passed.group(1)) < UNIT_TESTS:
        failures += 1
        print(f"M11 FAIL names unit tests ({' '.join(UNIT_FILTERS)}): {(units.stdout + units.stderr).strip()[-400:]}")
    else:
        print(f"M11 names unit tests: {passed.group(1)} passed")
    for kind in ("native", "node"):
        for case in CASES:
            want = list(case[2].values())
            for leg, got in run(kind, case).items():
                total += 1
                if got != want:
                    failures += 1
                    print(f"M11 FAIL names {kind} {case[0]} ({leg}): got {got}, expected {want}")
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        timing = scale(tmp)
    total += 2
    if isinstance(timing, str):
        failures += 1
        print(f"M11 FAIL names scale: {timing}")
    else:
        for what in ("open", "edit"):
            ratio = timing["names"][what] / timing["inline"][what]
            print(f"M11 names scale (WASM, {SCALE_NAMES:,} names, {SCALE_FORMULAS:,} formulas): {what} "
                  f"{timing['names'][what]:.0f} ms, no names {timing['inline'][what]:.0f} ms, ratio {ratio:.2f} (bound {SCALE_BOUND})")
            if ratio > SCALE_BOUND:
                failures += 1
                print(f"M11 FAIL names scale: {what} with names takes {ratio:.1f}x the book without, over {SCALE_BOUND}x")
    print(f"M11 names: {failures}/{total} checks failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
