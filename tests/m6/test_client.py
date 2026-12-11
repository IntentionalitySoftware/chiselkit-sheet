import copy
import io
import json
import socketserver
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler

from client import (Client, Failure, Http, Stdio, VERSION, catalogue, decode,
                    exercise, observe_replay, sse_response)


EMPTY = {"type": "object", "properties": {}, "additionalProperties": False}
UPDATE = {**EMPTY, "properties": {"units": {"type": "integer", "minimum": 1, "maximum": 4}},
          "required": ["units"]}
TRACE = {**EMPTY, "properties": {"kpi": {"type": "string", "enum": ["total"]}}, "required": ["kpi"]}
ONE, TWO = ["number", "3ff0000000000000"], ["number", "4000000000000000"]
INPUT, OUTPUT = [1, 1, 1], [1, 1, 2]


def proof(value, tx):
    return {"target": OUTPUT, "nodes": [
        {"cell": INPUT, "formula": None, "value": value, "last_tx": tx, "reads": []},
        {"cell": OUTPUT, "formula": "=A1", "value": value, "last_tx": None, "reads": [INPUT]}]}


CASE = {"undeclared_kpi": "Internal cost", "spec": {"tools": [
    {"name": "order", "writes": {"units": ["n", "Units", 0, 0]}, "inputSchema": UPDATE,
     "outputs": {"total": ["k", 1, "Total"]}},
    {"name": "summary", "writes": {}, "inputSchema": EMPTY, "outputs": {"total": ["k", 1, "Total"]}},
]}, "stages": [
    {"call": None, "values": {"total": ONE}, "trace": {"total": proof(ONE, 1)}},
    {"call": ["order", {"units": 2}], "values": {"total": TWO}, "trace": {"total": proof(TWO, 2)}}]}


class Example:
    """A tiny scripted wire peer, not a server built from the case or a candidate."""

    def __init__(self, updated=False):
        self.updated = updated
        self.initialized = False
        self.catalog = [{"name": n, "inputSchema": copy.deepcopy(s)} for n, s in [
            ("summary", EMPTY), ("trace_cell", TRACE), ("order", UPDATE)]]

    def exchange(self, request):
        method = request["method"]
        if method == "notifications/initialized":
            self.initialized = True
            return None
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            return {**reply, "result": {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                                        "serverInfo": {"name": "example", "version": "1"}}}
        assert self.initialized
        if method == "tools/list":
            return {**reply, "result": {"tools": self.catalog}}
        if method != "tools/call":
            return {**reply, "error": {"code": -32601, "message": "Method not found"}}
        name, args = (request["params"][k] for k in ("name", "arguments"))
        if name not in ("order", "summary", "trace_cell"):
            return {**reply, "error": {"code": -32602, "message": "Unknown tool"}}
        if name == "order" and args == {"units": 2}:
            self.updated = True
        elif name == "trace_cell" and args == {"kpi": "total"}:
            pass
        elif name != "summary" or args:
            return {**reply, "result": {"isError": True, "content": [{"type": "text", "text": "Invalid args"}]}}
        val = TWO if self.updated else ONE
        output = proof(val, 1 + self.updated) if name == "trace_cell" else {"total": val}
        return {**reply, "result": {"structuredContent": output, "content": []}}


class RefereeTests(unittest.TestCase):
    def test_live_and_replayed_state(self):
        live = exercise(Client(Example()), CASE)
        self.assertEqual(live, observe_replay(Client(Example(updated=True)), CASE))
        with self.assertRaises(Failure):
            observe_replay(Client(Example()), CASE)

    def test_bad_wire_answers_are_not_negative_evidence(self):
        for bad in ({"id": True, "result": {}}, {"id": 2, "result": {}}, {"id": 1, "result": {}, "error": {}},
                    {"id": 1, "error": {"code": True, "message": "unknown"}}):
            class Bad:
                def exchange(self, request):
                    return {"jsonrpc": "2.0", **bad}
            with self.subTest(bad=bad), self.assertRaises(Failure):
                Client(Bad()).request("initialize")
        with self.assertRaises(Failure):
            decode(b'{"id":1,"id":1}')

    def test_bad_catalogue(self):
        for edit in (lambda c: c.append({"name": "get_cell", "inputSchema": EMPTY}),
                     lambda c: c.append(c[0]), lambda c: c.pop(1),
                     lambda c: c[2]["inputSchema"].update(additionalProperties=True),
                     lambda c: c[1]["inputSchema"]["properties"]["kpi"].pop("enum")):
            peer = Example()
            edit(peer.catalog)
            client = Client(peer)
            client.initialize()
            with self.subTest(edit=edit), self.assertRaises(Failure):
                catalogue(client, CASE)

    def test_bad_calls_and_stale_proofs(self):
        def stale(data):
            data["nodes"][0]["last_tx"] = True

        def missing_edge(data):
            data["nodes"][1]["reads"] = []

        def rounded(data):
            data["total"] = ["number", "4000000000000001"]

        def extra(data):
            data["other"] = ONE

        for which, edit in (("trace_cell", stale), ("trace_cell", missing_edge), ("order", rounded),
                            ("summary", extra)):
            class Bad(Example):
                def exchange(self, request):
                    reply = super().exchange(request)
                    data = (reply or {}).get("result", {}).get("structuredContent")
                    if data is not None and request.get("params", {}).get("name") == which:
                        edit(data)
                    return reply
            with self.subTest(which=which, edit=edit), self.assertRaises(Failure):
                exercise(Client(Bad()), CASE)

    def test_negative_calls_must_fail_for_the_right_reason(self):
        for wanted in ("set_cell", "order", "trace_cell"):
            class Bad(Example):
                def exchange(self, request):
                    reply = super().exchange(request)
                    if request.get("params", {}).get("name") == wanted:
                        reply.pop("error", None)
                        reply["result"] = {"content": [], "structuredContent": {}}
                    return reply
            with self.subTest(wanted=wanted), self.assertRaises(Failure):
                exercise(Client(Bad()), CASE)
        class RegisteredRawTool(Example):
            def exchange(self, request):
                reply = super().exchange(request)
                if request.get("params", {}).get("name") == "set_cell":
                    reply["error"]["message"] = "Required argument missing"
                return reply
        with self.assertRaisesRegex(Failure, "no unknown-tool diagnostic"):
            exercise(Client(RegisteredRawTool()), CASE)


class TransportTests(unittest.TestCase):
    def test_stdio_exchange(self):
        script = ("import sys,json\nfor line in sys.stdin.buffer:\n msg=json.loads(line)\n"
                  " if 'id' in msg: print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':{}}),flush=True)")
        with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
            transport = Stdio(peer)
            self.assertIsNone(transport.exchange({"jsonrpc": "2.0", "method": "notifications/initialized"}))
            self.assertEqual(Client(transport).request("ping"), {})

    def test_http_session_notification_and_both_framings(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((message["method"], self.headers.get("Mcp-Session-Id"),
                              self.headers.get("MCP-Protocol-Version"), self.headers.get("Accept")))
                if "id" not in message:
                    self.send_response(202)
                    self.end_headers()
                    return
                init = message["method"] == "initialize"
                result = ({"protocolVersion": VERSION, "capabilities": {"tools": {}},
                           "serverInfo": {"name": "http", "version": "1"}} if init else {"tools": []})
                data = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
                self.send_response(200)
                if init:
                    self.send_header("Mcp-Session-Id", "gate-session")
                self.send_header("Content-Type", "application/json" if init else "text/event-stream")
                self.end_headers()
                self.wfile.write(data if init else b": keepalive\r\nevent: message\r\ndata: " + data + b"\r\n\r\n")

        with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                client = Client(Http(f"http://127.0.0.1:{server.server_address[1]}/mcp"))
                client.initialize()
                self.assertEqual(client.tools(), [])
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual([(m, session, version) for m, session, version, _ in calls], [
            ("initialize", None, None), ("notifications/initialized", "gate-session", VERSION),
            ("tools/list", "gate-session", VERSION)])
        self.assertTrue(all("text/event-stream" in accept and "application/json" in accept
                            for _, _, _, accept in calls))

    def test_incomplete_sse_is_not_a_reply(self):
        with self.assertRaises(Failure):
            sse_response(io.BytesIO(b":keepalive\n\n"))


if __name__ == "__main__":
    unittest.main()
