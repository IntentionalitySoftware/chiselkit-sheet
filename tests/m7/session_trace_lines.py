"""Each product observation must reach the log in one write: a kill can't tear it.

The host's stdout/stderr is one end of a SOCK_SEQPACKET pair, so every write(2)
arrives as one message with its boundary intact. Each message that carries
product M7 output must be whole `M7 {...}\n` lines.
"""

import os
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from session import do_session, fixture, update, volatile
from host import dump
from run import CLI


def collect(sock, out):
    while True:
        try:
            data = sock.recv(1 << 16)
        except OSError:
            return
        if not data:
            return
        out.append(data)


def check(kind, messages):
    product = [m for m in messages if m.startswith(b"M7 ")]
    torn = [m for m in product if not m.endswith(b"\n")
            or not all(line.startswith(b"M7 ") for line in m.splitlines())]
    if torn:
        sys.exit(f"{kind}: {len(torn)} product observations were written in pieces; "
                 f"a kill can tear them. First writes: {torn[:3]!r}")
    whole = sum(m.count(b"\n") for m in product)
    if not whole:
        sys.exit(f"{kind}: no product observations captured")
    print(f"{kind}: {whole} observations, each in one write")


def cli(directory):
    fixture(directory, "cli")
    dump(directory / "host.json", volatile.HOST)
    mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    messages = []
    reader = threading.Thread(target=collect, args=(mine, messages))
    reader.start()
    from client import Client, Stdio
    with subprocess.Popen([CLI, "stdio", "--bundle", "bundle.json", "--host", "host.json",
                           "--journal", "journal.jsonl"], cwd=directory, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=theirs.fileno(),
                          env={**os.environ, "M7_TRACE": "1"}) as proc:
        theirs.close()
        client = Client(Stdio(proc))
        client.initialize()
        update(client, 1, 9)
        update(client, 1, 9)
        proc.stdin.close()
        proc.wait(timeout=30)
    reader.join(10)
    mine.close()
    check("cli", messages)


def do(directory):
    fixture(directory, "do")
    mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    messages = []
    reader = threading.Thread(target=collect, args=(mine, messages))
    reader.start()

    class Log:
        def fileno(self):
            return theirs.fileno()
    with do_session(directory, volatile.HOST, Log()) as client:
        client.initialize()
        update(client, 1, 9)
        update(client, 1, 9)
    theirs.close()
    reader.join(10)
    mine.close()
    check("do", messages)


if __name__ == "__main__":
    for kind in sys.argv[1:] or ["do", "cli"]:
        with tempfile.TemporaryDirectory() as name:
            {"cli": cli, "do": do}[kind](Path(name))
