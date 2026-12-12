import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen

from host import journal_only, journals, server


class DiskHost(unittest.TestCase):
    def test_workerd_restarts_from_only_journal(self):
        script = """
export class FacadeObject {
  constructor(ctx) { this.sql = ctx.storage.sql }
  fetch() {
    this.sql.exec('CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, delta TEXT NOT NULL)');
    const n = this.sql.exec('SELECT COUNT(*) AS n FROM journal').one().n + 1;
    this.sql.exec('INSERT INTO journal VALUES (?, ?)', n, JSON.stringify({tx_id:n}));
    return Response.json(n);
  }
}
export default { fetch(req, env) {
  return env.FACADE.get(env.FACADE.idFromName(new URL(req.url).pathname)).fetch(req);
} }
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "worker.mjs").write_text(script)
            (root / "facade.wasm").write_bytes(b"\0asm\1\0\0\0")
            (root / "bundle.json").write_text("{}")
            state, restored = root / "original", root / "restored"
            for disk, expected in [(state, [1, 2, 1]), (restored, [3, 4, 2])]:
                with server(root, disk, {}) as url:
                    for key, n in zip(["A", "A", "B"], expected):
                        with urlopen(f"{url}/{key}", timeout=10) as reply:
                            self.assertEqual(n, json.load(reply))
                self.assertEqual(sorted([expected[1], expected[2]]),
                                 sorted(len(rows) for _, rows in journals(disk)))
                if disk == state:
                    journal_only(state, restored)
