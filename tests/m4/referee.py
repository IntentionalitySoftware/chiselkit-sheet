"""Ground truth never crosses the candidate's stdin boundary."""

import base64
import hashlib
import json
import random
import re
from collections import Counter


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def parse(text):
    def invalid(x):
        raise ValueError(f"not JSON: {x}")
    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def reference(book, labels):
    return {"s": book["sheets"], "n": book["names"], "p": labels["inputs"],
            "k": labels["kpis"], "t": labels["tables"], "f": labels["templates"]}


def catalogue(text, expected):
    actual = parse(text)
    check(isinstance(actual, dict) and actual.keys() == expected.keys(), "digest fields")
    # All six catalogues are sets; the engine, not the fixture, assigns handle indices.
    for key, want in expected.items():
        check(isinstance(actual[key], list), f"digest {key} is not an array")
        observed, target = Counter(map(wire, actual[key])), Counter(map(wire, want))
        check(observed == target,
              f"digest {key}: missing={list((target-observed).elements())[:2]}, "
              f"extra={list((observed-target).elements())[:2]}")
    return actual


def b64(data):
    return base64.b64encode(data).decode("ascii")


def compact_diff(tx, moved, digest):
    kpis = {}
    for idx, (_, *address) in enumerate(digest["k"]):
        kpis.setdefault(tuple(address), []).append(idx)
    k = []
    other = hashlib.sha256()
    count = 0
    for s, r, c, before, after in sorted(moved, key=lambda x: x[:3]):
        indices = kpis.get((s, r, c))
        if indices is None:
            count += 1
            other.update((wire([s, r, c, before, after]) + "\n").encode())
        else:
            k.extend([idx, before, after] for idx in indices)
    k.sort()
    ids = [i for i, _, _ in k]
    if all(v[0] == "number" for _, *values in k for v in values):
        values = b64(b"".join(bytes.fromhex(v[1]) for _, *values in k for v in values))
    else:
        values = [row[1:] for row in k]
    return {"tx": tx, "k": [ids, values], "other": [count, b64(other.digest())]}


def a1(text):
    letters, digits = re.fullmatch(r"\$?([A-Z]+)\$?(\d+)", text).groups()
    col = 0
    for ch in letters:
        col = col * 26 + ord(ch) - ord("A") + 1
    return int(digits), col


def patch_plan(book, labels, seed):
    """Emit abstract operations keyed by semantic catalogue entries, NOT candidate indices."""
    rng = random.Random(seed)
    inputs = {tuple(row[1:]): row for row in labels["inputs"]}
    triple = labels["triple"]
    check(len(triple) == 3 and len({tuple(x[:3]) for x in triple}) == 3, "not three assumptions")
    raw = {tuple(x[:3]): x[3] for x in book["cells"]}
    check(all(tuple(x[:3]) in inputs and raw[tuple(x[:3])] != x[3] for x in triple),
          "triple must change three labelled assumptions")
    first = [("p", inputs[tuple(x[:3])], (), x[3]) for x in triple]
    # Distinct writes let the state commitment distinguish a permutation of handles.
    parameters = [("p", item, (), str(47 + i)) for i, item in enumerate(labels["inputs"])]
    columns = []
    for t in labels["tables"]:
        _, top, _, last, headers = t
        for ci in range(len(headers)):
            offset = rng.randrange(last - top)
            columns.append(("t", t, (ci, offset), str(12000 + len(columns))))
    kpis = [("k", item, (), str(33000 + i)) for i, item in enumerate(labels["kpis"])]
    named = []
    for name, expr in book["names"]:
        tab, rect = expr.split("!")
        sheet, = [s for s, title in book["sheets"] if title == tab]
        start, _, end = rect.partition(":")

        top, left = a1(start)
        bottom, right = a1(end or start)
        for dr in sorted({0, bottom - top}):
            for dc in sorted({0, right - left}):
                named.append(("n", [name, sheet, top, left], (dr, dc), str(21000 + len(named))))
    rng.shuffle(parameters)
    rng.shuffle(columns)
    rng.shuffle(kpis)
    return [first, [], parameters, named, columns, kpis]


def direct(ops):
    def address(kind, item, args):
        if kind == "n":
            _, s, r, c = item
            return s, r + args[0], c + args[1]
        if kind != "t":
            return tuple(item[1:])
        ci, offset = args
        return item[0], item[1] + 1 + offset, item[2] + ci
    return [[*address(kind, item, args), raw] for kind, item, args, raw in ops]


def semantic(ops, digest):
    sheets = dict(digest["s"])
    result = []
    for kind, item, args, raw in ops:
        if kind == "n":
            name, = [name for name, _ in digest["n"] if name == item[0]]
            result.append(["n", name, *args, raw])
        elif kind == "t":
            col, offset = args
            sheet, header = sheets[item[0]], item[-1][col]
            idx, = [i for i, t in enumerate(digest["t"]) if sheets[t[0]] == sheet and header in t[-1]]
            result.append(["t", idx, header, offset, raw])
        else:
            label, sheet = item[0], sheets[item[1]]
            handle, = [h for h in digest[kind] if (h[0], sheets[h[1]]) == (label, sheet)]
            result.append([kind, sheets[handle[1]], handle[0], raw])
    return result


def declared_replay(book, plan):
    """A separate positive control. Never change the locked book or its budget wire."""
    from fixtures import letters
    sheets = dict(book["sheets"])
    names = list(book["names"])
    areas = {}
    def declare(key, s, r, c, bottom, right):
        name = "WriteArea_" + str(len(areas))
        check(all(n.casefold() != name.casefold() for n, _ in names), "schema collision")
        names.append([name, f"{sheets[s]}!${letters(c)}${r}:${letters(right)}${bottom}"])
        areas[key] = [name, s, r, c]

    replay = []
    for batch in plan:
        converted = []
        for kind, item, args, raw in batch:
            if kind not in ("t", "k"):
                converted.append((kind, item, args, raw))
                continue
            key = (kind, wire(item))
            if kind == "t":
                s, header, c, bottom, heads = item
                if key not in areas:
                    declare(key, s, header + 1, c, bottom, c + len(heads) - 1)
                col, offset = args
            else:
                _, s, r, c = item
                key = (kind, s, c)
                if key not in areas:
                    rows = [target[2] for k, target, _, _ in batch
                            if k == "k" and target[1] == s and target[3] == c]
                    declare(key, s, min(rows), c, max(rows), c)
                offset, col = r - areas[key][2], 0
            converted.append(("n", areas[key], (offset, col), raw))
        check(direct(converted) == direct(batch), "declared replay changed direct targets")
        replay.append(converted)
    return {**book, "names": names}, replay


def error_body(response, code, state=None):
    expected = {"error", "detail"} if state is None else {"error", "detail", "state"}
    check(response.keys() == expected and response["error"] is True and
          response.get("state") == state, f"expected atomic {code}; got {str(response)[:250]}")
    try:
        body = parse(response["detail"])
    except (TypeError, ValueError) as exc:
        raise AssertionError(f"expected JSON {code}, got {response['detail']!r}") from exc
    check(isinstance(body, dict) and body.get("code") == code, f"expected {code}: {body}")
    return body


def budget_error(response, budget, required=None):
    body = error_body(response, "BudgetExceeded")
    check(type(body.get("budget")) is int and body["budget"] == budget and
          type(body.get("required")) is int and body["required"] > budget and
          (required is None or body["required"] == required), f"invalid budget error: {body}")


def undeclared(response, state):
    hint = error_body(response, "UndeclaredExtent", state).get("hint")
    check(isinstance(hint, str) and "with_schema" in hint and "named range" in hint.lower(),
          f"missing declaration guidance: {hint}")
