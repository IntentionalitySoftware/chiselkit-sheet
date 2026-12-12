"""Hunt 2 regression: one whole-column MATCH costs more memory than a Durable Object isolate has.

whole.book.json is 17 cells. Its KPI is =INDEX(Data!A:A,MATCH(Inputs!B2,Data!A:A,0)) over ten data
rows. Loading it (and so every replayed row of its journal, since each recalculates the workbook)
grows the facade's WASM linear memory past 128 MiB, Cloudflare's per-isolate memory limit, which
also counts the JS heap (https://developers.cloudflare.com/workers/platform/limits/#memory). The
bounded twin =INDEX(Data!A1:A10,MATCH(Inputs!B2,Data!A1:A10,0)) gives the same value in 2 MiB.

  python3 -Bu tests/hunt/durable/whole_column.py          # whole-column book: FAILS at a87ef43
  python3 -Bu tests/hunt/durable/whole_column.py --twin   # bounded book: passes

Needs target/release/engine-facade-cli and facade/worker/build/pkg (cd facade/worker && npm run build).
"""
import json, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LIMIT_MIB = 128
PROBE = r"""
import { readFileSync } from "node:fs";
const [pkg, bundlePath] = process.argv.slice(2);
const { Facade, initSync } = await import(pkg + "/engine_facade_wasm.js");
const wasm = initSync({ module: readFileSync(pkg + "/engine_facade_wasm_bg.wasm") });
const host = JSON.stringify({ load: { clock_ms: 1704067200000, seed: 73 }, edit: { clock_ms: 1740787200000, seed: 227 } });
const f = new Facade(readFileSync(bundlePath, "utf8"), host, 0, new Uint8Array(8), { enabled: false });
const io = { lookup: () => undefined, applied: () => {}, clock: 0, entropy: new Uint8Array(8) };
const reply = JSON.parse(f.call(new TextEncoder().encode(JSON.stringify(
  { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "read_pick", arguments: {} } })), io));
console.log(JSON.stringify({ wasm_bytes: wasm.memory.buffer.byteLength, picked: reply.result.structuredContent.picked }));
"""


def main():
    which = "bounded" if sys.argv[1:] == ["--twin"] else "whole"
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        subprocess.run([ROOT / "target/release/engine-facade-cli", "generate", "--book", HERE / f"whole_column/{which}.book.json",
                        "--facade", HERE / "whole_column/app.facade.json", "--out", tmp / "bundle.json", "--budget", "1000000"],
                       check=True, capture_output=True)
        (tmp / "probe.mjs").write_text(PROBE)
        out = json.loads(subprocess.run(["node", tmp / "probe.mjs", ROOT / "facade/worker/build/pkg", tmp / "bundle.json"],
                                        check=True, capture_output=True, text=True).stdout)
    mib = out["wasm_bytes"] / 2**20
    assert out["picked"] == ["number", "4000000000000000"], out
    assert mib <= LIMIT_MIB, f"{which}: one load grows WASM linear memory to {mib:.0f} MiB > {LIMIT_MIB} MiB isolate limit"
    print(f"PASS: {which} book loads in {mib:.0f} MiB of WASM memory")


if __name__ == "__main__":
    main()
