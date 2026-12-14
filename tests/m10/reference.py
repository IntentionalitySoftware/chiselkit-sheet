"""The M8 session library on the same build (target/m5/wasm/tier3_xlsx.wasm,
the production M5 path) driven through tests/m8/node.mjs: the reference the
hosted Worker must agree with exactly (docs/contracts/m10.md §4)."""

import json
import subprocess

from common import ROOT

MODULE = ROOT / "target/m5/wasm/tier3_xlsx.wasm"


class Reference:
    def __init__(self):
        if not MODULE.exists():
            raise SystemExit(f"M10: {MODULE} is missing; run python3 tests/m9/build.py")
        self.proc = subprocess.Popen(["node", ROOT / "tests/m8/node.mjs", MODULE], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)

    def send(self, request, file=b""):
        print(json.dumps({"request": json.dumps(request), "file": list(file)}), file=self.proc.stdin, flush=True)
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("the M8 reference session closed")
        response = json.loads(line)
        if "file" in response:
            return {"file": bytes(response["file"])}
        return response["result"]

    def ok(self, request, file=b""):
        response = self.send(request, file)
        if "ok" not in response:
            raise RuntimeError(f"M8 reference refused {request.get('op')}: {response}")
        return response["ok"]

    def close(self):
        self.proc.stdin.close()
        self.proc.stdout.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
