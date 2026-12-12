"""Black-box request identity policy: no key is fresh; an old key returns its exact receipt."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from session import (check_digest, cli_session, do_session, exact, expected_deltas, fixture, require,
                     rows, update, volatile)
import client as m6_client


def result_bytes(wire):
    """Slice a validated JSON-RPC object's top-level result, preserving its original UTF-8 bytes."""
    text = wire.decode("utf-8")
    parser = json.JSONDecoder()

    def white(i):
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        return i

    i = white(0)
    require(text[i] == "{", "expected JSON-RPC object")
    while True:
        key, i = parser.raw_decode(text, white(i + 1))
        i = white(i)
        require(text[i] == ":", "expected member separator")
        start = white(i + 1)
        _, end = parser.raw_decode(text, start)
        if key == "result":
            return text[start:end].encode("utf-8")
        i = white(end)
        require(text[i] == ",", "expected top-level result")


def receipt(client, wire_id):
    captured = []

    def observe(wire):
        message = decode(wire)
        if message.get("id") == wire_id and "result" in message:
            captured.append(result_bytes(wire))
        return message

    decode = m6_client.decode
    # Each candidate runs in a separate process; only this single-threaded client is observed.
    with patch.object(m6_client, "decode", observe):
        values = update(client, 1, 9, wire_id=wire_id)
    require(len(captured) == 1, "expected one actual MCP result frame")
    return values, captured[0]


def unkeyed(directory, kind):
    fixture(directory, kind)
    start = do_session if kind == "do" else cli_session
    for host, sends in [(volatile.HOST, [(501, 2), (502, 3)]), (volatile.RESTART, [(501, 4)])]:
        with start(directory, host, None) as client:
            client.initialize()
            for wire_id, tx in sends:
                client.next_id = wire_id
                result = client.success("book_lots", {"units": 9})
                exact(result, volatile.values(host["edit"], tx, 15), f"unkeyed reply #{tx}")
    journal = rows(directory, kind)
    edit = {"edits": [[1, 9, 5, "9"]]}
    expected = expected_deltas([{"edits": volatile.BOOK["cells"]}, edit, edit, edit], volatile.HOST)
    expected[-1].update(volatile.RESTART["edit"])
    require(len(journal) == len(expected), "identical unkeyed calls must each append")
    for actual, row in zip(journal, expected, strict=True):
        exact({k: actual[k] for k in row}, row, "unkeyed journal")
    print(f"{kind}: unkeyed identical arguments each applied; durable txs 2,3,4")


def retained(directory, kind):
    fixture(directory, kind)
    start = do_session if kind == "do" else cli_session
    with start(directory, volatile.HOST, None) as client:
        client.initialize()
        first, original = receipt(client, 101)
        exact(first, volatile.values(volatile.HOST["edit"], 2, 15), "original keyed receipt")
        changed = update(client, 3, 8)
        exact(changed, volatile.values(volatile.HOST["edit"], 3, 14), "intervening mutation")
    before = rows(directory, kind)
    require([d["tx_id"] for d in before] == [1, 2, 3], "missing keyed updates")
    with start(directory, volatile.RESTART, None) as client:
        client.initialize()
        exact(client.success("review_lots_0", {}), changed, "intervening value after replay")
        cached, retry = receipt(client, 777)
        current = client.success("review_lots_0", {})
    after = rows(directory, kind)
    require(original == retry, f"{kind}: old logical key 1 returned different CallToolResult bytes "
            f"({hashlib.sha256(original).hexdigest()} != {hashlib.sha256(retry).hexdigest()}); "
            f"durable txs {[d['tx_id'] for d in after]}")
    exact(cached, first, "retained receipt")
    exact(current, changed, "old receipt must not rewind current workbook")
    require(after == before, "returning retained receipt changed journal")
    if kind == "do":
        check_digest(directory, volatile.HOST["edit"], 3, 8)
    print(f"{kind}: exact {len(retry)}-byte result retained across intervening edit and restart")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("kind", choices=("do", "cli"))
    args = p.parse_args()
    for probe in (unkeyed, retained):
        with tempfile.TemporaryDirectory() as name:
            probe(Path(name), args.kind)


if __name__ == "__main__":
    main()
