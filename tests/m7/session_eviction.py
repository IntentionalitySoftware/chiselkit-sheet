"""Idle eviction of a live Durable Object, with no process stop, must still conform.

workerd evicts an idle DO in-process (about 10 s). The next request re-opens it
from SQLite and the product logs Restart. The driver confirms no Crash because
none happened. The spec only reaches Restart from cold, after Crash.
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from session import do_session, event, extract, fixture, update
import volatile

IDLE_SECONDS = 30


def main(checker):
    with tempfile.TemporaryDirectory() as name:
        directory = Path(name)
        fixture(directory, "do")
        path = directory / "product.log"
        marks = []
        with path.open("xb", buffering=0) as log:
            def observe(action, rid=0):
                marks.append((os.fstat(log.fileno()).st_size, event(action, rid)))

            with do_session(directory, volatile.HOST, log) as client:
                client.initialize()
                observe("Send", 1)
                update(client, 1, 9)
                time.sleep(IDLE_SECONDS)
                observe("Send", 3)
                update(client, 3, 8)
        events = extract(path, marks)
        actions = [(e["action"], e["state"]["rid"], e["state"]["tx"]) for e in events]
        print(f"idle eviction trace: {actions}")
        assert ("Restart", 0, 2) in actions, "workerd did not evict the idle DO; session is vacuous"
        trace = directory / "eviction.jsonl"
        trace.write_text("".join(f'{{"action":"{a}","state":{{"rid":{r},"tx":{t}}}}}\n'
                                 for a, r, t in actions))
        rc = subprocess.run([checker, "conform", "-trace", trace, "-config", "spec/Receipt.cfg",
                             "spec/Workbook.tla"]).returncode
        sys.exit(f"idle eviction: everystate conform exit {rc}" if rc else 0)


if __name__ == "__main__":
    main(sys.argv[1])
