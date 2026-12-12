"""Black-box MCP client. The server never receives an oracle answer."""

import json
import os
import select
import time
from urllib.request import Request, urlopen


VERSION = "2025-06-18"
TIMEOUT = 60
LIMIT = 64 << 20


class Failure(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Failure(message)


def decode(wire):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"duplicate JSON member: {key}")
            result[key] = value
        return result

    def invalid(token):
        raise Failure(f"invalid JSON number: {token}")

    return json.loads(wire.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def encode(message):
    return json.dumps(message, separators=(",", ":"), allow_nan=False).encode()


class Stdio:
    """A launcher-owned process with binary PIPEs; stdout is NDJSON, not logs."""

    def __init__(self, process):
        self.process = process
        self.buffer = bytearray()

    def exchange(self, message):
        self.process.stdin.write(encode(message) + b"\n")
        self.process.stdin.flush()
        if "id" not in message:
            return None
        deadline = time.monotonic() + TIMEOUT
        fd = self.process.stdout.fileno()
        offset = 0
        while True:
            end = self.buffer.find(b"\n", offset)
            if end >= 0:
                line = self.buffer[:end]
                del self.buffer[:end + 1]
                obj = decode(line)
                if not notification(obj):
                    return obj
                offset = 0
                continue
            offset = len(self.buffer)
            require(offset <= LIMIT, "stdio message too large")
            remaining = deadline - time.monotonic()
            require(remaining > 0 and select.select([fd], [], [], remaining)[0], "stdio response timed out")
            chunk = os.read(fd, 65536)
            require(chunk, "stdio EOF before response")
            self.buffer.extend(chunk)


def notification(obj):
    return (isinstance(obj, dict) and obj.get("jsonrpc") == "2.0" and "id" not in obj
            and isinstance(obj.get("method"), str) and obj["method"].startswith("notifications/"))


def sse_response(stream):
    fields = []
    size = 0
    while size < LIMIT:
        line = stream.readline(LIMIT - size + 1)
        require(line, "SSE ended before response")
        size += len(line)
        require(size <= LIMIT, "SSE response too large")
        line = line.rstrip(b"\r\n")
        if not line and fields:
            message = decode(b"\n".join(fields))
            if not notification(message):
                return message
            fields.clear()
        elif line.startswith(b"data:"):
            fields.append(line[5:].removeprefix(b" "))
    raise Failure("SSE response too large")


class Http:
    """Streamable HTTP POST, with either JSON or SSE response framing."""

    def __init__(self, url):
        self.url = url
        self.session = None

    def exchange(self, message):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if message["method"] != "initialize":
            headers["MCP-Protocol-Version"] = VERSION
        if self.session is not None:
            headers["Mcp-Session-Id"] = self.session
        request = Request(self.url, data=encode(message), headers=headers)
        with urlopen(request, timeout=TIMEOUT) as reply:
            if "id" not in message:
                require(reply.status == 202 and not reply.read(1), "expected empty HTTP 202 notification ack")
                return None
            require(reply.status == 200, f"expected HTTP 200, got {reply.status}")
            if message["method"] == "initialize":
                self.session = reply.headers.get("Mcp-Session-Id")
            content_type = reply.headers.get_content_type()
            if content_type == "text/event-stream":
                return sse_response(reply)
            require(content_type == "application/json", f"unexpected MCP content type {content_type}")
            body = reply.read(LIMIT + 1)
            require(len(body) <= LIMIT, "HTTP response too large")
            return decode(body)


class RpcError(Exception):
    def __init__(self, error):
        self.code = error["code"]
        self.message = error["message"]
        super().__init__(f"RPC {self.code}: {error['message']}")


class Client:
    def __init__(self, transport):
        self.transport = transport
        self.next_id = 1

    def request(self, method, params=None):
        ident = self.next_id
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": ident, "method": method}
        if params is not None:
            message["params"] = params
        reply = self.transport.exchange(message)
        require(isinstance(reply, dict) and reply.get("jsonrpc") == "2.0", f"{method}: not a JSON-RPC 2.0 response")
        require(type(reply.get("id")) is int and reply["id"] == ident, f"{method}: wrong response id")
        require(("result" in reply) != ("error" in reply), f"{method}: expected one result or error")
        if "error" in reply:
            error = reply["error"]
            require(isinstance(error, dict) and type(error.get("code")) is int
                    and isinstance(error.get("message"), str), f"{method}: malformed RPC error")
            raise RpcError(error)
        require(isinstance(reply["result"], dict), f"{method}: expected MCP result object")
        return reply["result"]

    def initialize(self):
        result = self.request("initialize", {"protocolVersion": VERSION, "capabilities": {},
                              "clientInfo": {"name": "m6-gate", "version": "1"}})
        require(result.get("protocolVersion") == VERSION, "initialize: unsupported protocol version")
        caps = result.get("capabilities")
        require(isinstance(caps, dict) and isinstance(caps.get("tools"), dict), "initialize: no tools capability")
        require(set(caps) <= {"tools", "logging"}, "initialize: extra application capability")
        info = result.get("serverInfo")
        require(isinstance(info, dict) and all(isinstance(info.get(k), str) for k in ("name", "version")),
                "initialize: invalid serverInfo")
        self.transport.exchange({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tools(self):
        result = self.request("tools/list", {})
        entries = []
        cursors = set()
        while True:
            require(isinstance(result.get("tools"), list), "tools/list: missing tools array")
            entries.extend(result["tools"])
            require(len(entries) <= 9, "tools/list: too many tools")
            if "nextCursor" not in result:
                return entries
            cursor = result["nextCursor"]
            require(isinstance(cursor, str) and cursor not in cursors and len(cursors) < 9, "invalid nextCursor")
            cursors.add(cursor)
            result = self.request("tools/list", {"cursor": cursor})

    def call(self, name, arguments):
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        require(isinstance(result.get("content"), list) and type(result.get("isError", False)) is bool,
                f"{name}: malformed CallToolResult")
        return result

    def success(self, name, arguments):
        result = self.call(name, arguments)
        require(not result.get("isError"), f"{name}: unexpected tool error")
        require(isinstance(result.get("structuredContent"), dict), f"{name}: missing structuredContent")
        return result["structuredContent"]


def exact(actual, expected, path):
    """Compare tagged values and proofs without Python's True == 1 shortcut."""
    require(type(actual) is type(expected), f"{path}: wrong JSON type")
    if isinstance(expected, dict):
        require(actual.keys() == expected.keys(), f"{path}: different object members")
        for key in expected:
            exact(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        require(len(actual) == len(expected), f"{path}: different length")
        for index, value in enumerate(expected):
            exact(actual[index], value, f"{path}[{index}]")
    else:
        require(actual == expected, f"{path}: expected {expected!r}, got {actual!r}")


def normalized_schema(schema):
    """Only annotations and required/enum ordering are immaterial in this grammar."""
    require(isinstance(schema, dict), "invalid inputSchema")
    result = dict(schema)
    for key in ("$schema", "description", "title"):
        result.pop(key, None)
    for key in ("required", "enum"):
        if key in result:
            require(isinstance(result[key], list) and all(isinstance(x, str) for x in result[key]),
                    f"invalid {key} in schema")
            result[key] = sorted(result[key])
    if "properties" in result:
        props = result["properties"]
        require(isinstance(props, dict), "invalid schema properties")
        result["properties"] = {k: normalized_schema(v) for k, v in props.items()}
    for key in ("minimum", "maximum"):
        if type(result.get(key)) is float and result[key].is_integer():
            result[key] = int(result[key])
    return result


def catalogue(client, case):
    declared = case["spec"]["tools"]
    schemas = {tool["name"]: tool["inputSchema"] for tool in declared}
    aliases = sorted({name for tool in declared for name in tool["outputs"]})
    schemas["trace_cell"] = {"type": "object", "properties": {"kpi": {"type": "string", "enum": aliases}},
                             "required": ["kpi"], "additionalProperties": False}
    entries = client.tools()
    seen = set()
    for tool in entries:
        require(isinstance(tool, dict) and isinstance(tool.get("name"), str), "tools/list: malformed tool")
        name = tool["name"]
        require(name in schemas and name not in seen, f"tools/list: undeclared or duplicate {name}")
        exact(normalized_schema(tool.get("inputSchema")), normalized_schema(schemas[name]), name + ".inputSchema")
        seen.add(name)
    require(seen == schemas.keys(), f"tools/list: missing {sorted(schemas.keys() - seen)}")


def rejection(client, name, args, unknown=False):
    try:
        result = client.call(name, args)
    except RpcError as exc:
        require(exc.code == -32602, f"{name}: expected invalid params / unknown tool, got {exc}")
        if unknown:
            message = exc.message.lower()
            require("tool" in message and any(term in message for term in ("unknown", "not found", "no such")),
                    f"{name}: no unknown-tool diagnostic ({exc})")
        return
    require(not unknown and result.get("isError") is True, f"{name}: expected rejection")


def negative_calls(client, case):
    # A listed-tool allowlist alone does not prove the dispatcher uses it.
    for name, arguments in (("set_cell", {"sheet": 1, "row": 1, "col": 1, "value": "1"}),
                            ("apply_batch", {"cells": [[1, 1, 1, "1"]]}),
                            ("ck_session", {"op": "create", "clock_ms": "0", "seed": "1"}),
                            ("open", {"clock_ms": "0", "seed": "1"}),
                            ("read", {"handle": "a", "ref": "A1", "limit": 1, "formulas": False}),
                            ("apply", {"handle": "a", "edits": [{"ref": "A1", "input": "1"}]}),
                            ("apply_semantic_patch", {"ops": []}), ("get_cell", {"cell": "A1"})):
        rejection(client, name, arguments, unknown=True)
    try:
        client.request("set_cell", {})
    except RpcError as exc:
        require(exc.code == -32601, "raw JSON-RPC method was not unknown")
    else:
        raise Failure("raw JSON-RPC method was reachable")

    rejection(client, "trace_cell", {"kpi": "A1"})
    rejection(client, "trace_cell", {"kpi": case["undeclared_kpi"]})
    alias = next(iter(case["stages"][0]["trace"]))
    rejection(client, "trace_cell", {"kpi": alias, "cell": "A1"})
    first = case["stages"][1]["call"]
    name, valid = first
    schema = next(t["inputSchema"] for t in case["spec"]["tools"] if t["name"] == name)
    key = schema["required"][0]
    rejection(client, name, {**valid, "cell": "A1"})
    rejection(client, name, {k: v for k, v in valid.items() if k != key})
    rejection(client, name, {**valid, key: "not a number"})
    rejection(client, name, {**valid, key: schema["properties"][key]["maximum"] + 1})


def read_state(client, case, stage):
    values = {}
    proofs = {}
    for tool in case["spec"]["tools"]:
        if not tool["writes"]:
            name = tool["name"]
            reply = client.success(name, {})
            exact(reply, {k: stage["values"][k] for k in tool["outputs"]}, name)
            values.update(reply)
    exact(values, stage["values"], "read tools combined")
    require(stage["trace"], "oracle supplied no trace targets")
    for alias, proof in stage["trace"].items():
        reply = client.success("trace_cell", {"kpi": alias})
        exact(reply, proof, f"trace_cell({alias})")
        proofs[alias] = reply
    return {"values": values, "trace": proofs}


def exercise(client, case):
    client.initialize()
    catalogue(client, case)
    negative_calls(client, case)
    tools = {tool["name"]: tool for tool in case["spec"]["tools"]}
    observed = read_state(client, case, case["stages"][0])
    for stage in case["stages"][1:]:
        name, args = stage["call"]
        reply = client.success(name, args)
        exact(reply, {k: stage["values"][k] for k in tools[name]["outputs"]}, name)
        observed = read_state(client, case, stage)
    return observed


def observe_replay(client, case):
    client.initialize()
    catalogue(client, case)
    return read_state(client, case, case["stages"][-1])
